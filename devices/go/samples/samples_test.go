package samples

import (
	"encoding/json"
	"fmt"
	"strings"
	"testing"

	dev "github.com/Mizumawari/noogenesis/devices/go/device"
)

func mk(t *testing.T, kind, params string) dev.Device {
	t.Helper()
	c := Config{ID: kind + "1", Kind: kind, Params: json.RawMessage(params)}
	sp, err := c.Spec()
	if err != nil {
		t.Fatal(err)
	}
	d, err := sp.Factory()
	if err != nil {
		t.Fatal(err)
	}
	return d
}

func e(id, typ, ent string, at, mag float64, key string) dev.Event {
	return dev.Event{ID: id, Type: typ, Entity: ent, ObservedAt: at, Magnitude: mag,
		Confidence: 1, DedupKey: key, Schema: dev.SchemaVersion}
}

func types(evs []dev.Event) []string {
	var s []string
	for _, x := range evs {
		s = append(s, x.Type)
	}
	return s
}

func TestUnknownKindAndBadParams(t *testing.T) {
	if _, err := (Config{ID: "x", Kind: "nope"}).Spec(); err == nil {
		t.Error("unknown kind accepted")
	}
	bad := map[string]string{
		"watchdog":   `{"tolerance":1}`,
		"rate":       `{"count":1}`,
		"integrator": `{"threshold_on":1,"threshold_off":2}`,
		"threshold":  `{"types":[]}`,
	}
	for k, p := range bad {
		if _, err := (Config{ID: "x", Kind: k, Params: json.RawMessage(p)}).Spec(); err == nil {
			t.Errorf("%s accepted bad params %s", k, p)
		}
	}
}

func TestManifestsDeclareSafeClasses(t *testing.T) {
	for _, k := range Kinds() {
		m := mk(t, k, "").Manifest()
		if m.Kind != k || m.Version == "" || len(m.Subscribes) == 0 {
			t.Errorf("%s: incomplete manifest %+v", k, m)
		}
		if m.SafetyClass == dev.Act {
			t.Errorf("%s: sample devices must not be 'act'", k)
		}
	}
}

func TestWatchdogMatchesPythonBehaviour(t *testing.T) {
	w := mk(t, "watchdog", `{"expected_interval":10,"tolerance":3}`)
	w.Handle(e("h1", "heartbeat", "a", 0, 0, ""))
	if len(w.Tick(25)) != 0 {
		t.Fatal("gap too early")
	}
	g := w.Tick(31)
	if len(g) != 1 || g[0].Type != "data_gap" || !strings.Contains(g[0].EvidenceRef, "gap_seconds=31.0") {
		t.Fatalf("gap: %+v", g)
	}
	if len(w.Tick(60)) != 0 {
		t.Fatal("gap re-emitted")
	}
	if got := types(w.Handle(e("h2", "heartbeat", "a", 70, 0, ""))); fmt.Sprint(got) != "[data_recovered]" {
		t.Fatalf("recovery: %v", got)
	}
}

func TestThresholdWithCooldown(t *testing.T) {
	d := mk(t, "threshold", `{"types":["major_anomaly"],"min_magnitude":3,"cooldown":100}`)
	if len(d.Handle(e("1", "major_anomaly", "a", 0, 2, ""))) != 0 {
		t.Fatal("below threshold escalated")
	}
	out := d.Handle(e("2", "major_anomaly", "a", 1, 5, ""))
	if len(out) != 1 || out[0].Type != "escalation" || out[0].EvidenceRef != "2" {
		t.Fatalf("escalation: %+v", out)
	}
	if len(d.Handle(e("3", "major_anomaly", "a", 50, 5, ""))) != 0 {
		t.Fatal("cooldown ignored")
	}
	if len(d.Handle(e("4", "major_anomaly", "b", 50, 5, ""))) != 1 {
		t.Fatal("cooldown should be per entity")
	}
}

func TestRateCountsDistinctKeysOnly(t *testing.T) {
	d := mk(t, "rate", `{"types":["minor_anomaly"],"window":60,"count":3,"cooldown":100}`)
	for i := 0; i < 10; i++ { // one flapping key: never escalates
		if len(d.Handle(e(fmt.Sprint(i), "minor_anomaly", "a", float64(i), 1, "same"))) != 0 {
			t.Fatal("flapping key escalated")
		}
	}
	d.Handle(e("x1", "minor_anomaly", "a", 20, 1, "k1"))
	out := d.Handle(e("x2", "minor_anomaly", "a", 21, 1, "k2"))
	if len(out) != 1 || !strings.Contains(out[0].EvidenceRef, "x2") {
		t.Fatalf("rate: %+v", out)
	}
}

func TestRateWindowExpires(t *testing.T) {
	d := mk(t, "rate", `{"window":10,"count":2}`)
	d.Handle(e("1", "minor_anomaly", "a", 0, 1, "k1"))
	if len(d.Handle(e("2", "minor_anomaly", "a", 50, 1, "k2"))) != 0 {
		t.Fatal("expired entry counted")
	}
}

func TestIntegratorIntegratesDecaysAndHysteresis(t *testing.T) {
	g := mk(t, "integrator", `{"weights":{"sig":1},"tau":100,"threshold_on":3,"threshold_off":1,"cooldown":0}`)
	var fired int
	for i := 0; i < 4; i++ {
		fired += len(g.Handle(e(fmt.Sprint(i), "sig", "a", float64(i), 1, fmt.Sprint("k", i))))
	}
	if fired != 1 {
		t.Fatalf("weak signals should integrate to one escalation, got %d", fired)
	}
	// Immediately after: disarmed until activation falls below threshold_off.
	if len(g.Handle(e("x", "sig", "a", 5, 5, "kx"))) != 0 {
		t.Fatal("re-fired while disarmed")
	}
	spread := mk(t, "integrator", `{"weights":{"sig":1},"tau":5}`)
	for i := 0; i < 10; i++ {
		if len(spread.Handle(e(fmt.Sprint(i), "sig", "b", float64(i*100), 1, fmt.Sprint("k", i)))) != 0 {
			t.Fatal("decayed signals should not integrate")
		}
	}
}

func TestIntegratorNoveltyDiscount(t *testing.T) {
	g := mk(t, "integrator", `{"weights":{"sig":1},"tau":1000,"threshold_on":2.5,"threshold_off":0.5}`)
	// Same key repeated: 1 + 1/2 + 1/3 + 1/4 = 2.08 < 2.5
	for i := 0; i < 4; i++ {
		if len(g.Handle(e(fmt.Sprint(i), "sig", "a", float64(i), 1, "same"))) != 0 {
			t.Fatal("repeated key should lose novelty")
		}
	}
}

func TestSnapshotRestoreRoundTripAllKinds(t *testing.T) {
	stream := []dev.Event{
		e("1", "heartbeat", "a", 0, 0, ""),
		e("2", "minor_anomaly", "a", 1, 1, "k1"),
		e("3", "minor_anomaly", "a", 2, 1, "k2"),
		e("4", "major_anomaly", "a", 3, 5, ""),
	}
	for _, k := range Kinds() {
		a := mk(t, k, "")
		for _, x := range stream[:2] {
			a.Handle(x)
		}
		snap, err := a.Snapshot()
		if err != nil {
			t.Fatal(err)
		}
		b := mk(t, k, "")
		if err := b.Restore(snap); err != nil {
			t.Fatalf("%s: %v", k, err)
		}
		for _, x := range stream[2:] {
			ra, rb := a.Handle(x), b.Handle(x)
			ja, _ := json.Marshal(ra)
			jb, _ := json.Marshal(rb)
			if string(ja) != string(jb) {
				t.Fatalf("%s diverged after restore:\n%s\n%s", k, ja, jb)
			}
		}
		ta, tb := a.Tick(1000), b.Tick(1000)
		ja, _ := json.Marshal(ta)
		jb, _ := json.Marshal(tb)
		if string(ja) != string(jb) {
			t.Fatalf("%s tick diverged", k)
		}
	}
}

func TestRuntimeWithSamplesIsDeterministicInSyncMode(t *testing.T) {
	run := func() string {
		var sb strings.Builder
		var specs []dev.Spec
		for _, k := range Kinds() {
			sp, _ := Config{ID: k, Kind: k}.Spec()
			specs = append(specs, sp)
		}
		rt, _ := dev.New(specs, func(x dev.Event) { b, _ := json.Marshal(x); sb.Write(b) }, dev.Options{})
		for i := 0; i < 200; i++ {
			ent := fmt.Sprintf("e%d", i%5)
			rt.Dispatch(e(fmt.Sprint("hb", i), "heartbeat", ent, float64(i*10), 0, ""))
			rt.Dispatch(e(fmt.Sprint("m", i), "minor_anomaly", ent, float64(i*10), 1, fmt.Sprint("k", i%7)))
			if i%9 == 0 {
				rt.Dispatch(e(fmt.Sprint("M", i), "major_anomaly", ent, float64(i*10), 4, ""))
			}
			rt.Tick(float64(i * 10))
		}
		return sb.String()
	}
	if a, b := run(), run(); a != b || a == "" {
		t.Fatal("sync mode not deterministic or produced nothing")
	}
}
