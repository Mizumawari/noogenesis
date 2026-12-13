package main

// Restart-first acceptance tests (second-pass review on PR #4, issue #5).

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/Mizumawari/noogenesis/devices/go/persist"
)

const restartCfg = `{"max_hops": 2, "devices": [
 {"id": "wd", "kind": "watchdog", "params": {"expected_interval": 10, "tolerance": 3,
   "expected": [{"source": "hb", "entity": "a"}, {"source": "hb", "entity": "b"}], "start": 0}},
 {"id": "rate", "kind": "rate", "params": {"window": 60, "count": 3, "cooldown": 100}},
 {"id": "sal", "kind": "integrator"}]}`

func writeCfg(t *testing.T, body string) string {
	t.Helper()
	p := filepath.Join(t.TempDir(), "host.json")
	if err := os.WriteFile(p, []byte(body), 0o600); err != nil {
		t.Fatal(err)
	}
	return p
}

// stream: heartbeats every 10 s for a and b, bursts of minor anomalies,
// b goes silent between 400 and 700 s, and a 10-hour hole if hole is set.
func stream(hole bool) string {
	var sb strings.Builder
	n := 0
	add := func(src, typ, ent string, at float64, key string) {
		n++
		fmt.Fprintf(&sb, `{"id":"%s-%d","source":"%s","observed_at":%g,"type":"%s","entity":"%s","dedup_key":"%s"}`+"\n",
			src, n, src, at, typ, ent, key)
	}
	times := []float64{}
	for ts := 0.0; ts <= 1000; ts += 10 {
		times = append(times, ts)
	}
	if hole {
		for ts := 37000.0; ts <= 37500; ts += 10 {
			times = append(times, ts)
		}
	}
	for _, ts := range times {
		add("hb", "heartbeat", "a", ts, "")
		if ts < 400 || ts > 700 {
			add("hb", "heartbeat", "b", ts, "")
		}
		if int(ts)%200 == 50 {
			for k := 0; k < 4; k++ {
				add("sensor", "minor_anomaly", "a", ts+float64(k), fmt.Sprintf("k%d", k))
			}
		}
	}
	return sb.String()
}

func base(t *testing.T, cfg string) flags {
	return flags{cfg: writeCfg(t, cfg), tick: 5, start: 0, end: math.NaN(), keep: 3,
		wallNow: time.Now, health: filepath.Join(t.TempDir(), "health.json")}
}

func runOut(t *testing.T, f flags, input string) ([]map[string]any, error) {
	t.Helper()
	var out, errb bytes.Buffer
	err := run(f, strings.NewReader(input), &out, &errb)
	var evs []map[string]any
	for _, l := range strings.Split(strings.TrimSpace(out.String()), "\n") {
		if l == "" {
			continue
		}
		var m map[string]any
		if e := json.Unmarshal([]byte(l), &m); e != nil {
			t.Fatalf("bad output line %q: %v", l, e)
		}
		evs = append(evs, m)
	}
	return evs, err
}

func keyOf(e map[string]any) string {
	return persist.KeyFor(fmt.Sprint(e["source"]), fmt.Sprint(e["id"]))
}

func norm(e map[string]any) string { b, _ := json.Marshal(e); return string(b) } // map keys sorted

func equalMaps(a, b map[string]string) bool {
	if len(a) != len(b) {
		return false
	}
	for k, v := range a {
		if b[k] != v {
			return false
		}
	}
	return true
}

func readReport(t *testing.T, path string) Report {
	t.Helper()
	b, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	var v struct{ Report Report }
	if err := json.Unmarshal(b, &v); err != nil {
		t.Fatal(err)
	}
	return v.Report
}

// 1. Kill mid-stream at many points, restore in a fresh process, compare
// with an uninterrupted reference.
func TestCrashRestartEquivalence(t *testing.T) {
	input := stream(false)
	ref := base(t, restartCfg)
	ref.state = t.TempDir()
	want, err := runOut(t, ref, input)
	if err != nil {
		t.Fatal(err)
	}
	refState, _ := persist.Load(ref.state)
	wantPayload := map[string]string{}
	for _, e := range want {
		wantPayload[keyOf(e)] = norm(e)
	}

	total := int64(strings.Count(input, "\n"))
	totalDups, points := 0, 0
	for crash := int64(13); crash < total; crash += 11 {
		f := base(t, restartCfg)
		f.state, f.every, f.crashAfter = t.TempDir(), 40, crash
		first, err := runOut(t, f, input)
		if err != errCrash {
			t.Fatalf("crash at %d: %v", crash, err)
		}
		f2 := f
		f2.crashAfter, f2.resume = 0, true
		second, err := runOut(t, f2, input)
		if err != nil {
			t.Fatalf("resume after crash at %d: %v", crash, err)
		}
		rep := readReport(t, f2.health)
		committed := crash / 40 * 40
		if committed > 0 && (!rep.Resumed || rep.SkippedEvents != committed) {
			t.Fatalf("crash at %d: report %+v", crash, rep)
		}
		got := map[string]string{}
		for _, e := range append(first, second...) {
			k, p := keyOf(e), norm(e)
			if prev, ok := got[k]; ok {
				if prev != p {
					t.Fatalf("crash at %d: re-emitted %s with a different payload:\n%s\n%s", crash, k, prev, p)
				}
				totalDups++
				continue
			}
			got[k] = p
		}
		if !equalMaps(got, wantPayload) {
			t.Fatalf("crash at %d: outputs differ from the uninterrupted run", crash)
		}
		final, _ := persist.Load(f2.state)
		for id, data := range refState.States {
			if !bytes.Equal(final.States[id], data) {
				t.Fatalf("crash at %d: state of %s differs from uninterrupted run", crash, id)
			}
		}
		points++
	}
	if totalDups == 0 {
		t.Fatal("no crash point re-emitted anything; the test does not exercise at-least-once")
	}
	t.Logf("%d crash points equivalent to the uninterrupted run; %d outputs re-emitted with the same ids",
		points, totalDups)
}

// 2. A ten-hour hole: gaps are labelled, nothing is fabricated, stale
// escalations are marked expired for the consumer.
func TestTenHourOutageIsLabelledNotFabricated(t *testing.T) {
	input := stream(true)
	f := base(t, restartCfg)
	f.state, f.outbox = t.TempDir(), filepath.Join(t.TempDir(), "esc.jsonl")
	lines := strings.Split(strings.TrimSpace(input), "\n")
	cut := 0
	for i, l := range lines { // first run stops at the hole (host suspended)
		if strings.Contains(l, `"observed_at":37000,`) {
			cut = i
			break
		}
	}
	if _, err := runOut(t, f, strings.Join(lines[:cut], "\n")+"\n"); err != nil {
		t.Fatal(err)
	}
	f.resume = true
	out, err := runOut(t, f, input)
	if err != nil {
		t.Fatal(err)
	}
	var gaps, recovered []string
	for _, e := range out {
		at := e["observed_at"].(float64)
		switch e["type"] {
		case "data_gap":
			gaps = append(gaps, fmt.Sprint(e["entity"]))
			if at < 1000 || at > 1100 {
				t.Fatalf("gap reported at %v, want just after the last heartbeat", at)
			}
		case "data_recovered":
			recovered = append(recovered, fmt.Sprint(e["entity"]))
			if at != 37000 {
				t.Fatalf("recovery at %v", at)
			}
		default:
			if at > 1100 && at < 37000 {
				t.Fatalf("fabricated output during the outage: %v", e)
			}
		}
	}
	sort.Strings(gaps)
	if strings.Join(gaps, ",") != "a,b" || len(recovered) != 2 {
		t.Fatalf("gaps %v recovered %v", gaps, recovered)
	}
	ob := persist.Outbox{Path: f.outbox, AcksPath: f.outbox + ".acks"}
	live, expired, err := ob.Pending(37000)
	if err != nil || len(expired) == 0 {
		t.Fatalf("stale escalations should be expired at the consumer: live %d expired %d %v",
			len(live), len(expired), err)
	}
}

// 3. Damaged newest generation: fall back to the previous good one, replay
// from its cursor, no duplicate outbox entries.
func TestCorruptGenerationFallsBackAndOutboxStaysUnique(t *testing.T) {
	input := stream(false)
	f := base(t, restartCfg)
	f.state, f.every, f.outbox = t.TempDir(), 50, filepath.Join(t.TempDir(), "esc.jsonl")
	if _, err := runOut(t, f, input); err != nil {
		t.Fatal(err)
	}
	l, _ := persist.Load(f.state)
	newest := l.Manifest.Generation
	matches, _ := filepath.Glob(filepath.Join(f.state, fmt.Sprintf("gen-%010d", newest), "*.state"))
	os.WriteFile(matches[0], []byte("garbage"), 0o600)
	f.resume = true
	if _, err := runOut(t, f, input); err != nil {
		t.Fatal(err)
	}
	rep := readReport(t, f.health)
	if !rep.FellBack || rep.Generation != newest-1 || len(rep.Problems) == 0 || rep.Committed != newest+1 {
		t.Fatalf("report: %+v", rep)
	}
	entries, _ := (&persist.Outbox{Path: f.outbox}).Entries()
	seen := map[string]bool{}
	for _, e := range entries {
		if seen[e.Key] {
			t.Fatalf("duplicate outbox entry %s", e.Key)
		}
		seen[e.Key] = true
	}
	if len(entries) == 0 {
		t.Fatal("no escalations reached the outbox")
	}
}

// 4. Desired state: retired devices never come back; disabled devices keep
// their state; changed config resets state explicitly.
func TestDesiredStateRetiredDisabledAndChanged(t *testing.T) {
	input := stream(false)
	dir := t.TempDir()
	run1 := base(t, restartCfg)
	run1.state = dir
	if _, err := runOut(t, run1, input); err != nil {
		t.Fatal(err)
	}
	// retire rate, disable sal, change watchdog tolerance
	cfg2 := strings.Replace(restartCfg, `{"id": "rate", "kind": "rate",`, `{"id": "rate", "state": "retired", "kind": "rate",`, 1)
	cfg2 = strings.Replace(cfg2, `{"id": "sal", "kind": "integrator"}`, `{"id": "sal", "kind": "integrator", "state": "disabled"}`, 1)
	cfg2 = strings.Replace(cfg2, `"tolerance": 3`, `"tolerance": 4`, 1)
	run2 := base(t, cfg2)
	run2.state, run2.resume = dir, true
	if _, err := runOut(t, run2, input+fmt.Sprintf(`{"id":"late","source":"hb","observed_at":2000,"type":"heartbeat","entity":"a"}`)+"\n"); err != nil {
		t.Fatal(err)
	}
	rep := readReport(t, run2.health)
	if len(rep.Reset) != 1 || !strings.HasPrefix(rep.Reset[0], "wd:") ||
		strings.Join(rep.Carried, ",") != "sal" || strings.Join(rep.Retired, ",") != "rate" {
		t.Fatalf("report: %+v", rep)
	}
	// re-enable sal (state restored), and try to bring rate back (refused)
	run3 := base(t, restartCfg)
	run3.state, run3.resume = dir, true
	if _, err := runOut(t, run3, input); err == nil || !strings.Contains(err.Error(), "resurrected") {
		t.Fatalf("retired device resurrected: %v", err)
	}
	cfg4 := strings.Replace(restartCfg, `{"id": "rate", "kind": "rate",`, `{"id": "rate2", "kind": "rate",`, 1)
	cfg4 = strings.Replace(cfg4, `"tolerance": 3`, `"tolerance": 4`, 1)
	run4 := base(t, cfg4)
	run4.state, run4.resume = dir, true
	if _, err := runOut(t, run4, input+`{"id":"late","source":"hb","observed_at":2000,"type":"heartbeat","entity":"a"}`+"\n"); err != nil {
		t.Fatal(err)
	}
	rep = readReport(t, run4.health)
	restored := strings.Join(rep.Restored, ",")
	if !strings.Contains(restored, "sal") || !strings.Contains(restored, "wd") || strings.Join(rep.Retired, ",") != "rate" {
		t.Fatalf("re-enable: %+v", rep)
	}
}

// 5. The consumer (a model or agent) is unavailable for a while: devices
// keep producing escalations into the outbox; on its next invocation the
// consumer sees what is pending, what expired, and acknowledges.
func TestConsumerUnavailableUsesOutbox(t *testing.T) {
	f := base(t, restartCfg)
	f.state, f.outbox = t.TempDir(), filepath.Join(t.TempDir(), "esc.jsonl")
	if _, err := runOut(t, f, stream(false)); err != nil {
		t.Fatal(err)
	}
	ob := persist.Outbox{Path: f.outbox, AcksPath: f.outbox + ".acks"}
	live, _, err := ob.Pending(1000)
	if err != nil || len(live) == 0 {
		t.Fatalf("pending: %v %v", live, err)
	}
	if err := ob.Ack([]string{live[0].Key}); err != nil {
		t.Fatal(err)
	}
	again, _, _ := ob.Pending(1000)
	if len(again) != len(live)-1 {
		t.Fatalf("ack not applied: %d -> %d", len(live), len(again))
	}
}

// 6. Live mode: downtime since the last committed tick is reported, not
// silently skipped.
func TestLiveResumeReportsDowntime(t *testing.T) {
	t0 := time.Unix(1_800_000_000, 0)
	f := base(t, restartCfg)
	f.state, f.live, f.tick = t.TempDir(), true, 0.01
	f.wallNow = func() time.Time { return t0 }
	if _, err := runOut(t, f, ""); err != nil {
		t.Fatal(err)
	}
	f.resume = true
	f.wallNow = func() time.Time { return t0.Add(10 * time.Hour) }
	out, err := runOut(t, f, "")
	if err != nil {
		t.Fatal(err)
	}
	if len(out) == 0 || out[0]["type"] != "runtime_gap" ||
		!strings.Contains(fmt.Sprint(out[0]["evidence_ref"]), "downtime_seconds=36000.0") {
		t.Fatalf("no runtime_gap: %v", out)
	}
	if rep := readReport(t, f.health); math.Abs(rep.DowntimeSec-36000) > 1 {
		t.Fatalf("report downtime %v", rep.DowntimeSec)
	}
}

func TestStateDirectoryIsNotSilentlyReused(t *testing.T) {
	f := base(t, restartCfg)
	f.state = t.TempDir()
	if _, err := runOut(t, f, stream(false)); err != nil {
		t.Fatal(err)
	}
	if _, err := runOut(t, f, stream(false)); err == nil || !strings.Contains(err.Error(), "-resume") {
		t.Fatalf("existing state reused without -resume: %v", err)
	}
	f.resume = true
	if _, err := runOut(t, f, `{"id":"other","source":"x","observed_at":0,"type":"heartbeat","entity":"a"}`+"\n"); err == nil {
		t.Fatal("different input accepted against the cursor")
	}
}

// A config change resets a device's counter; its new incarnation must not
// reuse event ids, so nothing conflicts in the outbox.
func TestConfigChangeDoesNotReuseEventIDs(t *testing.T) {
	input := stream(true)
	lines := strings.Split(strings.TrimSpace(input), "\n")
	f := base(t, restartCfg)
	f.state, f.outbox = t.TempDir(), filepath.Join(t.TempDir(), "esc.jsonl")
	first, err := runOut(t, f, strings.Join(lines[:len(lines)/3], "\n")+"\n")
	if err != nil {
		t.Fatal(err)
	}
	cfg2 := strings.Replace(restartCfg, `{"id": "sal", "kind": "integrator"}`,
		`{"id": "sal", "kind": "integrator", "params": {"cooldown": 50}}`, 1)
	f2 := base(t, cfg2)
	f2.state, f2.outbox, f2.resume = f.state, f.outbox, true
	second, err := runOut(t, f2, input)
	if err != nil {
		t.Fatal(err)
	}
	rep := readReport(t, f2.health)
	if rep.Outbox.Conflicts != 0 || len(rep.Reset) != 1 {
		t.Fatalf("report: %+v", rep)
	}
	prefixes := map[string]bool{}
	for _, e := range append(first, second...) {
		if e["source"] == "sal" {
			id := fmt.Sprint(e["id"])
			prefixes[id[:strings.LastIndex(id, "-")]] = true
		}
	}
	if len(prefixes) != 2 {
		t.Fatalf("expected two incarnations of sal, got %v", prefixes)
	}
}

func TestSecondWriterIsRefused(t *testing.T) {
	dir := t.TempDir()
	release, err := persist.Lock(filepath.Join(dir, "LOCK"))
	if err != nil {
		t.Fatal(err)
	}
	defer release()
	f := base(t, restartCfg)
	f.state = dir
	if _, err := runOut(t, f, stream(false)); err == nil || !strings.Contains(err.Error(), "locked") {
		t.Fatalf("second writer not refused: %v", err)
	}
}

// A running producer must not hold the outbox lock between commits:
// a consumer acks while devrun is still reading input (VPS shadow
// 2026-12-12: lifetime lock made ack impossible in -live mode).
func TestConsumerAcksWhileProducerRuns(t *testing.T) {
	f := base(t, restartCfg)
	f.state, f.outbox, f.every = t.TempDir(), filepath.Join(t.TempDir(), "esc.jsonl"), 50
	ob := persist.Outbox{Path: f.outbox, AcksPath: f.outbox + ".acks"}
	lines := strings.SplitAfter(stream(false), "\n")
	half := len(lines) / 2
	pr, pw := io.Pipe()
	defer pw.Close() // unblock the producer if the test fails early
	done := make(chan error, 1)
	go func() {
		var out, errb bytes.Buffer
		done <- run(f, pr, &out, &errb)
	}()
	if _, err := io.WriteString(pw, strings.Join(lines[:half], "")); err != nil {
		t.Fatal(err)
	}
	var live []persist.Entry
	for deadline := time.Now().Add(10 * time.Second); len(live) == 0; {
		if time.Now().After(deadline) {
			t.Fatal("no escalation committed to the outbox mid-run")
		}
		time.Sleep(10 * time.Millisecond)
		l, x, _ := ob.Pending(1000)
		live = append(l, x...)
	}
	// devrun is still running (stdin open). Ack under the same lock path
	// devoutbox uses.
	unlock, err := persist.LockWait(f.outbox+".lock", 5*time.Second)
	if err != nil {
		t.Fatalf("consumer could not take the outbox lock while producer runs: %v", err)
	}
	if err := ob.Ack([]string{live[0].Key}); err != nil {
		t.Fatal(err)
	}
	unlock()
	// A second producer on the same outbox is refused while the first runs,
	// even with its own state directory (lifetime FILE.producer.lock).
	f2 := f
	f2.state = t.TempDir()
	f2.health = filepath.Join(t.TempDir(), "health2.json")
	if _, err := runOut(t, f2, stream(false)); err == nil || !errors.Is(err, persist.ErrLocked) ||
		!strings.Contains(err.Error(), "outbox producer") {
		t.Fatalf("second producer on same outbox not refused: %v", err)
	}
	// The refused producer's attempt must not block the consumer.
	unlock, err = persist.LockWait(f.outbox+".lock", 5*time.Second)
	if err != nil {
		t.Fatalf("consumer lock after refused producer: %v", err)
	}
	if len(live) > 1 {
		if err := ob.Ack([]string{live[1].Key}); err != nil {
			t.Fatal(err)
		}
	}
	unlock()
	if _, err := io.WriteString(pw, strings.Join(lines[half:], "")); err != nil {
		t.Fatal(err)
	}
	pw.Close()
	if err := <-done; err != nil {
		t.Fatalf("producer failed after concurrent ack: %v", err)
	}
	al, ax, _ := ob.Pending(1000)
	for _, e := range append(al, ax...) {
		if e.Key == live[0].Key {
			t.Fatalf("acked key %s pending again", e.Key)
		}
	}
}

// Live mode: when input goes silent, watchdog escalations emitted on Tick()
// must be committed to the durable outbox before stdin closes.
func TestLiveSilentTickCommitsEscalations(t *testing.T) {
	f := base(t, restartCfg)
	f.state, f.outbox = t.TempDir(), filepath.Join(t.TempDir(), "esc.jsonl")
	f.live, f.tick = true, 0.02
	var mu sync.Mutex
	cur := time.Unix(100, 0)
	f.wallNow = func() time.Time {
		mu.Lock()
		defer mu.Unlock()
		cur = cur.Add(15 * time.Second)
		return cur
	}
	pr, pw := io.Pipe()
	defer pw.Close()
	done := make(chan error, 1)
	go func() {
		var out, errb bytes.Buffer
		done <- run(f, pr, &out, &errb)
	}()
	ob := persist.Outbox{Path: f.outbox, AcksPath: f.outbox + ".acks"}
	var found bool
	for deadline := time.Now().Add(5 * time.Second); !found; {
		if time.Now().After(deadline) {
			t.Fatal("silent live tick escalation did not reach outbox before EOF")
		}
		time.Sleep(15 * time.Millisecond)
		live, exp, _ := ob.Pending(1_000_000)
		found = len(live)+len(exp) > 0
	}
	pw.Close()
	if err := <-done; err != nil {
		t.Fatalf("live devrun failed: %v", err)
	}
}

// -outbox without -state: escalations must still reach the durable outbox.
func TestOutboxWithoutStateStillAppends(t *testing.T) {
	f := base(t, restartCfg)
	f.outbox = filepath.Join(t.TempDir(), "esc.jsonl")
	if _, err := runOut(t, f, stream(false)); err != nil {
		t.Fatal(err)
	}
	ob := persist.Outbox{Path: f.outbox, AcksPath: f.outbox + ".acks"}
	live, exp, err := ob.Pending(1_000_000)
	if err != nil {
		t.Fatal(err)
	}
	if len(live)+len(exp) == 0 {
		t.Fatal("escalations were dropped with -outbox but no -state")
	}
}
