package samples

// Regression tests for the independent review on PR #4.

import (
	"encoding/json"
	"fmt"
	"strings"
	"testing"

	dev "github.com/Mizumawari/noogenesis/devices/go/device"
)

func es(id, src, typ, ent string, at, mag float64, key, sens string) dev.Event {
	return dev.Event{ID: id, Source: src, Type: typ, Entity: ent, ObservedAt: at,
		Magnitude: mag, Confidence: 1, DedupKey: key, Sensitivity: sens,
		Schema: dev.SchemaVersion}
}

func TestSensitivityPropagatesToDerivedEvents(t *testing.T) {
	thr := mk(t, "threshold", `{"min_magnitude":1,"cooldown":0}`)
	if out := thr.Handle(es("1", "s", "major_anomaly", "a", 0, 5, "", "restricted")); out[0].Sensitivity != "restricted" {
		t.Fatalf("threshold: %q", out[0].Sensitivity)
	}
	rate := mk(t, "rate", `{"count":2,"cooldown":0}`)
	rate.Handle(es("1", "s", "minor_anomaly", "a", 0, 1, "k1", "internal"))
	if out := rate.Handle(es("2", "s", "minor_anomaly", "a", 1, 1, "k2", "public")); out[0].Sensitivity != "internal" {
		t.Fatalf("rate mixed evidence: %q", out[0].Sensitivity)
	}
	g := mk(t, "integrator", `{"weights":{"sig":1},"threshold_on":1.5,"threshold_off":0.5,"cooldown":0}`)
	g.Handle(es("1", "s", "sig", "a", 0, 1, "k1", "restricted"))
	out := g.Handle(es("2", "s", "sig", "a", 1, 1, "k2", "public"))
	if len(out) != 1 || out[0].Sensitivity != "restricted" {
		t.Fatalf("integrator: %+v", out)
	}
	w := mk(t, "watchdog", `{"expected_interval":10}`)
	w.Handle(es("h", "hb", "heartbeat", "a", 0, 0, "", "internal"))
	if gap := w.Tick(100); gap[0].Sensitivity != "internal" {
		t.Fatalf("watchdog: %q", gap[0].Sensitivity)
	}
}

func TestWatchdogExpectedStreamsAndPerSource(t *testing.T) {
	w := mk(t, "watchdog", `{"expected_interval":10,"expected":[{"source":"hb","entity":"a"}],"start":0}`)
	gaps := w.Tick(31)
	if len(gaps) != 1 || gaps[0].Entity != "a" || !strings.Contains(gaps[0].EvidenceRef, "stream=hb") {
		t.Fatalf("never-started stream not reported: %+v", gaps)
	}
	w2 := mk(t, "watchdog", `{"expected_interval":10}`)
	w2.Handle(es("1", "s1", "heartbeat", "a", 0, 0, "", ""))
	w2.Handle(es("2", "s2", "heartbeat", "a", 0, 0, "", ""))
	w2.Handle(es("3", "s1", "heartbeat", "a", 25, 0, "", ""))
	gaps = w2.Tick(35)
	if len(gaps) != 1 || !strings.Contains(gaps[0].EvidenceRef, "stream=s2") ||
		gaps[0].DedupKey != "data_gap:s2:a" {
		t.Fatalf("per-source tracking: %+v", gaps)
	}
	if _, err := (Config{ID: "w", Kind: "watchdog",
		Params: json.RawMessage(`{"expected":[{"source":"","entity":"a"}]}`)}).Spec(); err == nil {
		t.Fatal("empty expected source accepted")
	}
}

func TestIntegratorTwoIsolatedStrongEventsBothFire(t *testing.T) {
	g := mk(t, "integrator", `{"weights":{"sig":1},"tau":10,"threshold_on":3,"threshold_off":1,"cooldown":100}`)
	if len(g.Handle(es("1", "s", "sig", "a", 0, 5, "k1", ""))) != 1 {
		t.Fatal("first strong event did not fire")
	}
	if len(g.Handle(es("2", "s", "sig", "a", 1000, 5, "k2", ""))) != 1 {
		t.Fatal("second strong event after a quiet period was swallowed")
	}
}

func TestIntegratorStateIsPruned(t *testing.T) {
	g := mk(t, "integrator", `{"weights":{"sig":1},"tau":1,"novelty_horizon":10,"cooldown":1}`).(*Integrator)
	for i := 0; i < 3*pruneEvery; i++ {
		g.Handle(es(fmt.Sprint(i), "s", "sig", fmt.Sprintf("e%d", i), float64(i)*10, 0.1,
			fmt.Sprintf("k%d", i), ""))
	}
	keys, ents := g.StateSize()
	if keys > pruneEvery+10 || ents > pruneEvery+10 {
		t.Fatalf("state not bounded: %d keys, %d entities", keys, ents)
	}
}

func TestRateStateIsPruned(t *testing.T) {
	r := mk(t, "rate", `{"window":5,"count":3,"cooldown":5}`).(*Rate)
	for i := 0; i < 3*pruneEvery; i++ {
		r.Handle(es(fmt.Sprint(i), "s", "minor_anomaly", fmt.Sprintf("e%d", i), float64(i)*10, 1, "k", ""))
	}
	if n := len(r.State.Recent); n > pruneEvery+10 {
		t.Fatalf("rate state not bounded: %d", n)
	}
}

// End to end, no model: heartbeats stop -> watchdog emits data_gap ->
// integrator (routed by the runtime) escalates.
func TestHeartbeatLossToEscalationWithoutModel(t *testing.T) {
	wd, _ := Config{ID: "wd", Kind: "watchdog",
		Params: json.RawMessage(`{"expected_interval":10,"tolerance":3}`)}.Spec()
	sal, _ := Config{ID: "sal", Kind: "integrator"}.Spec()
	var out []dev.Event
	rt, err := dev.New([]dev.Spec{wd, sal}, func(e dev.Event) { out = append(out, e) },
		dev.Options{MaxHops: 2})
	if err != nil {
		t.Fatal(err)
	}
	for ts := 0.0; ts <= 50; ts += 10 {
		rt.Dispatch(es(fmt.Sprint("hb", ts), "hb", "heartbeat", "a", ts, 0, "", "internal"))
		rt.Tick(ts)
	}
	for ts := 60.0; ts <= 200; ts += 10 { // heartbeats stop
		rt.Tick(ts)
	}
	var types []string
	for _, e := range out {
		types = append(types, e.Type+"/"+e.Source)
	}
	if strings.Join(types, ",") != "data_gap/wd,escalation/sal" {
		t.Fatalf("chain: %v", types)
	}
	if out[1].Sensitivity != "internal" || !strings.Contains(out[1].EvidenceRef, out[0].ID) {
		t.Fatalf("escalation lineage/sensitivity: %+v", out[1])
	}
}
