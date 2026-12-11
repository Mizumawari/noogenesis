package device

import (
	"bufio"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"
)

// counter is a minimal stateful test device.
type counter struct {
	subs    []string
	N       int `json:"n"`
	panicAt int
	tick    bool
}

func (c *counter) Manifest() Manifest {
	return Manifest{Kind: "counter", Version: "0", Subscribes: c.subs,
		SafetyClass: Observe, Stateful: true, Tick: c.tick}
}
func (c *counter) Handle(ev Event) []Event {
	c.N++
	if c.panicAt > 0 && c.N == c.panicAt {
		panic("boom")
	}
	return []Event{{ID: ev.ID + "-seen", Source: "counter", Type: "seen", Entity: ev.Entity,
		Confidence: 1, Schema: SchemaVersion}}
}
func (c *counter) Tick(now float64) []Event {
	return []Event{{ID: "tick", Source: "counter", Type: "tick", Entity: "t", ObservedAt: now,
		Confidence: 1, Schema: 1}}
}
func (c *counter) Snapshot() ([]byte, error) { return json.Marshal(c) }
func (c *counter) Restore(b []byte) error    { return json.Unmarshal(b, c) }

func ev(id, typ, ent string) Event {
	return Event{ID: id, Source: "t", Type: typ, Entity: ent, Confidence: 1, Schema: SchemaVersion}
}

func evAt(id, typ, ent string, at float64) Event {
	e := ev(id, typ, ent)
	e.ObservedAt = at
	return e
}

func spec(id string, c *counter) Spec {
	return Spec{ID: id, Factory: func() (Device, error) { cp := *c; return &cp, nil }}
}

func collect() (func(Event), func() []Event) {
	var mu sync.Mutex
	var out []Event
	return func(e Event) { mu.Lock(); out = append(out, e); mu.Unlock() },
		func() []Event { mu.Lock(); defer mu.Unlock(); return append([]Event(nil), out...) }
}

func mustStart(t *testing.T, r *Runtime) {
	t.Helper()
	if err := r.Start(); err != nil {
		t.Fatal(err)
	}
}

func mustStop(t *testing.T, r *Runtime) {
	t.Helper()
	if err := r.Stop(); err != nil {
		t.Fatal(err)
	}
}

// ---- schema ----

func TestParseEventDefaultsAndValidation(t *testing.T) {
	e, err := ParseEvent([]byte(`{"id":"a","source":"s","observed_at":1,"type":"x","entity":"e"}`))
	if err != nil || e.Confidence != 1 || e.Magnitude != 1 || e.Schema != 1 || e.Sensitivity != "public" {
		t.Fatalf("defaults not applied: %+v %v", e, err)
	}
}

func TestGoldenSchemaFixtures(t *testing.T) {
	dir := filepath.Join("..", "..", "..", "schema", "golden")
	read := func(name string) []string {
		f, err := os.Open(filepath.Join(dir, name))
		if err != nil {
			t.Fatal(err)
		}
		defer f.Close()
		var lines []string
		sc := bufio.NewScanner(f)
		for sc.Scan() {
			if strings.TrimSpace(sc.Text()) != "" {
				lines = append(lines, sc.Text())
			}
		}
		return lines
	}
	for _, l := range read("valid.jsonl") {
		if _, err := ParseEvent([]byte(l)); err != nil {
			t.Errorf("valid line rejected: %s: %v", l, err)
		}
	}
	for _, l := range read("invalid.jsonl") {
		if _, err := ParseEvent([]byte(l)); err == nil {
			t.Errorf("invalid line accepted: %s", l)
		}
	}
}

func TestMostRestrictive(t *testing.T) {
	if MostRestrictive() != "public" || MostRestrictive("internal", "", "restricted", "public") != "restricted" {
		t.Fatal("MostRestrictive wrong")
	}
	if NewEscalation("x", "s", "e", 0, 1, LevelLocal, "r", "internal", nil).Sensitivity != "internal" {
		t.Fatal("escalation dropped sensitivity")
	}
}

// ---- construction ----

type badManifest struct{ counter }

func (b *badManifest) Manifest() Manifest { panic("manifest boom") }

func TestSpecAndManifestValidation(t *testing.T) {
	ok := func() (Device, error) { return &counter{subs: []string{"x"}}, nil }
	if _, err := New([]Spec{{ID: "a", Factory: ok}, {ID: "a", Factory: ok}}, nil, Options{}); err == nil {
		t.Error("duplicate id accepted")
	}
	for _, bad := range []string{"", ".", "..", "../x", "a/b", `a\b`, "x y", strings.Repeat("a", 129)} {
		if _, err := New([]Spec{{ID: bad, Factory: ok}}, nil, Options{}); err == nil {
			t.Errorf("unsafe id %q accepted", bad)
		}
	}
	cases := map[string]Factory{
		"nil device":     func() (Device, error) { return nil, nil },
		"manifest panic": func() (Device, error) { return &badManifest{}, nil },
		"factory panic":  func() (Device, error) { panic("factory boom") },
		"never runs":     func() (Device, error) { return &counter{}, nil },
	}
	for name, f := range cases {
		if _, err := New([]Spec{{ID: "d", Factory: f}}, nil, Options{}); err == nil {
			t.Errorf("%s accepted", name)
		}
	}
}

// ---- routing ----

func TestRoutingByTypeAndEntityWithoutDuplicates(t *testing.T) {
	emit, got := collect()
	rt, err := New([]Spec{
		spec("any", &counter{subs: []string{"x"}}),
		{ID: "only-b", Entity: "b", Factory: func() (Device, error) { return &counter{subs: []string{"x"}}, nil }},
		spec("star", &counter{subs: []string{"*"}}),
		spec("both", &counter{subs: []string{"x", "*", "x"}}),
	}, emit, Options{})
	if err != nil {
		t.Fatal(err)
	}
	rt.Dispatch(ev("1", "x", "a"))
	rt.Dispatch(ev("2", "x", "b"))
	rt.Dispatch(ev("3", "y", "b"))
	h := map[string]int64{}
	for _, x := range rt.Health() {
		h[x.ID] = x.Handled
	}
	if h["any"] != 2 || h["only-b"] != 1 || h["star"] != 3 || h["both"] != 3 {
		t.Fatalf("routing wrong: %v", h)
	}
	if len(got()) != 9 {
		t.Fatalf("emitted %d", len(got()))
	}
}

func TestTicksOnlyToTickingDevices(t *testing.T) {
	emit, got := collect()
	rt, _ := New([]Spec{spec("t", &counter{tick: true}), spec("n", &counter{subs: []string{"x"}})}, emit, Options{})
	rt.Tick(10)
	if len(got()) != 1 || got()[0].ObservedAt != 10 {
		t.Fatalf("ticks: %+v", got())
	}
}

// ---- failure containment ----

func TestPanicIsolationRestartAndDisable(t *testing.T) {
	rt, _ := New([]Spec{
		spec("bad", &counter{subs: []string{"x"}, panicAt: 1}),
		spec("good", &counter{subs: []string{"x"}}),
	}, nil, Options{RestartLimit: 2})
	for i := 0; i < 5; i++ {
		rt.Dispatch(ev("e", "x", "a"))
	}
	h := rt.Health()
	if h[0].Enabled || h[0].Panics != 2 || !strings.Contains(h[0].LastErr, "boom") {
		t.Fatalf("bad device not disabled after limit: %+v", h[0])
	}
	if !h[1].Enabled || h[1].Handled != 5 {
		t.Fatalf("good device affected: %+v", h[1])
	}
}

type badSnap struct{ counter }

func (b *badSnap) Snapshot() ([]byte, error) { panic("snap boom") }

type badRestore struct{ counter }

func (b *badRestore) Restore([]byte) error { panic("restore boom") }

func TestPanicsOutsideHandleAreContained(t *testing.T) {
	rt, _ := New([]Spec{{ID: "s", Factory: func() (Device, error) {
		return &badSnap{counter{subs: []string{"x"}}}, nil
	}}}, nil, Options{})
	if _, err := rt.SnapshotAll(); err == nil || !strings.Contains(err.Error(), "snap boom") {
		t.Fatalf("snapshot panic not reported: %v", err)
	}
	rt2, _ := New([]Spec{
		{ID: "r", Factory: func() (Device, error) {
			return &badRestore{counter{subs: []string{"x"}, panicAt: 1}}, nil
		}},
		spec("ok", &counter{subs: []string{"x"}}),
	}, nil, Options{RestartLimit: 5})
	rt2.byID["r"].lastSnap = []byte(`{}`)
	rt2.Dispatch(ev("1", "x", "a"))
	rt2.Dispatch(ev("2", "x", "a"))
	h := rt2.Health()
	if h[0].ID != "ok" || h[0].Handled != 2 || h[1].Enabled || !strings.Contains(h[1].LastErr, "restore boom") {
		t.Fatalf("restore panic not contained: %+v", h)
	}
	if err := rt2.RestoreStates(map[string][]byte{"r": []byte(`{}`)}); err == nil {
		t.Fatal("restore panic via RestoreStates not reported")
	}
	rt3, _ := New([]Spec{spec("c", &counter{subs: []string{"x"}})}, func(Event) { panic("emit boom") }, Options{})
	rt3.Dispatch(ev("1", "x", "a"))
	if rt3.EmitFailures() != 1 {
		t.Fatalf("emit failures = %d", rt3.EmitFailures())
	}
}

// ---- snapshots ----

func TestSnapshotAllRestoreStates(t *testing.T) {
	mk := func() *Runtime {
		rt, _ := New([]Spec{spec("c", &counter{subs: []string{"x"}})}, nil, Options{})
		return rt
	}
	a := mk()
	for i := 0; i < 3; i++ {
		a.Dispatch(ev("e", "x", "a"))
	}
	st, err := a.SnapshotAll()
	if err != nil {
		t.Fatal(err)
	}
	b := mk()
	if err := b.RestoreStates(st); err != nil {
		t.Fatal(err)
	}
	b.Dispatch(ev("e", "x", "a"))
	if n := b.byID["c"].dev.(*counter).N; n != 4 {
		t.Fatalf("restored counter = %d, want 4", n)
	}
	if err := b.RestoreStates(map[string][]byte{"ghost": []byte(`{}`)}); err == nil {
		t.Fatal("state for unknown device accepted")
	}
	mustStart(t, b)
	if err := b.RestoreStates(st); err == nil {
		t.Error("restore after Start should fail")
	}
	mustStop(t, b)
}

func TestDevicesInfoChangesWithConfig(t *testing.T) {
	mk := func(cfg map[string]any) DeviceInfo {
		rt, _ := New([]Spec{{ID: "c", Config: cfg, Factory: func() (Device, error) {
			return &counter{subs: []string{"x"}}, nil
		}}}, nil, Options{})
		return rt.Devices()[0]
	}
	a, b := mk(map[string]any{"k": 1}), mk(map[string]any{"k": 2})
	if a.ConfigHash == b.ConfigHash || a.Kind != "counter" || a.Version != "0" || !a.Stateful {
		t.Fatalf("device info: %+v %+v", a, b)
	}
}

// ---- async delivery, ordering, backpressure ----

func TestAsyncDeliversAllWithoutDropsWhenInboxLarge(t *testing.T) {
	emit, got := collect()
	specs := make([]Spec, 50)
	for i := range specs {
		specs[i] = spec(fmt.Sprintf("c%02d", i), &counter{subs: []string{"x"}})
	}
	rt, _ := New(specs, emit, Options{InboxSize: 1000})
	mustStart(t, rt)
	for i := 0; i < 200; i++ {
		rt.Dispatch(ev("e", "x", "a"))
	}
	if err := rt.Barrier(); err != nil {
		t.Fatal(err)
	}
	if _, err := rt.SnapshotAll(); err != nil {
		t.Fatal(err)
	}
	mustStop(t, rt)
	if len(got()) != 50*200 {
		t.Fatalf("got %d", len(got()))
	}
}

// order records the ids it sees.
type order struct {
	counter
	Seen  []string  `json:"seen"`
	Times []float64 `json:"times"`
	gate  chan struct{}
}

func (o *order) Handle(ev Event) []Event {
	if o.gate != nil {
		<-o.gate
	}
	o.Seen = append(o.Seen, ev.ID)
	o.Times = append(o.Times, ev.ObservedAt)
	return nil
}

func TestWorkerModeDeliversAllInOrderPerDevice(t *testing.T) {
	const nDev, nEv = 97, 300
	devs := make([]*order, nDev)
	specs := make([]Spec, nDev)
	for i := range specs {
		i := i
		specs[i] = Spec{ID: fmt.Sprintf("d%03d", i), Entity: fmt.Sprintf("e%03d", i),
			Factory: func() (Device, error) {
				devs[i] = &order{counter: counter{subs: []string{"x"}}}
				return devs[i], nil
			}}
	}
	rt, _ := New(specs, nil, Options{Workers: 4, InboxSize: 100000})
	mustStart(t, rt)
	for j := 0; j < nEv; j++ {
		for i := 0; i < nDev; i++ {
			rt.Dispatch(ev(fmt.Sprintf("m%04d", j), "x", fmt.Sprintf("e%03d", i)))
		}
	}
	rt.Barrier()
	mustStop(t, rt)
	for i, d := range devs {
		if len(d.Seen) != nEv {
			t.Fatalf("device %d saw %d", i, len(d.Seen))
		}
		for j, id := range d.Seen {
			if id != fmt.Sprintf("m%04d", j) {
				t.Fatalf("device %d out of order at %d", i, j)
			}
		}
	}
}

func TestCriticalNeverDroppedAndChronologyKept(t *testing.T) {
	gate := make(chan struct{})
	o := &order{counter: counter{subs: []string{"x", "alarm"}}, gate: gate}
	rt, _ := New([]Spec{{ID: "s", Factory: func() (Device, error) { return o, nil }}},
		nil, Options{InboxSize: 2, Critical: []string{"alarm"}})
	mustStart(t, rt)
	done := make(chan struct{})
	go func() {
		for i := 0; i < 30; i++ { // two ordinary observations, then one critical
			rt.Dispatch(evAt(fmt.Sprintf("o%02da", i), "x", "a", float64(3*i)))
			rt.Dispatch(evAt(fmt.Sprintf("o%02db", i), "x", "a", float64(3*i+1)))
			rt.Dispatch(evAt(fmt.Sprintf("c%02d", i), "alarm", "a", float64(3*i+2)))
		}
		close(done)
	}()
	time.Sleep(20 * time.Millisecond)
	close(gate)
	<-done
	rt.Barrier()
	mustStop(t, rt)
	h := rt.Health()[0]
	if h.Handled+h.Dropped != 90 || h.Dropped == 0 {
		t.Fatalf("handled %d dropped %d", h.Handled, h.Dropped)
	}
	crit := 0
	for i, id := range o.Seen {
		if strings.HasPrefix(id, "c") {
			crit++
		}
		if i > 0 && o.Times[i] < o.Times[i-1] {
			t.Fatalf("time went backwards at %s: %v", id, o.Times)
		}
	}
	if crit != 30 {
		t.Fatalf("critical events dropped: %d of 30", crit)
	}
}

func TestBackpressureDropsIncomingAndCounts(t *testing.T) {
	for _, workers := range []int{0, 1} {
		gate := make(chan struct{})
		specs := []Spec{{ID: "s", Factory: func() (Device, error) {
			return &order{counter: counter{subs: []string{"x"}}, gate: gate}, nil
		}}}
		if workers > 0 {
			specs = append(specs, spec("t", &counter{subs: []string{"x"}}))
		}
		rt, _ := New(specs, nil, Options{InboxSize: 4, Workers: workers})
		mustStart(t, rt)
		for i := 0; i < 20; i++ {
			rt.Dispatch(ev("e", "x", "a"))
		}
		close(gate)
		rt.Barrier()
		mustStop(t, rt)
		var handled, dropped int64
		for _, h := range rt.Health() {
			handled += h.Handled
			dropped += h.Dropped
			if h.Queued != 0 {
				t.Fatalf("queued after barrier: %+v", h)
			}
		}
		if dropped == 0 || handled+dropped != int64(20*len(specs)) {
			t.Fatalf("workers=%d handled %d dropped %d", workers, handled, dropped)
		}
	}
}

func TestConcurrentProducersWithBarrierAndSnapshot(t *testing.T) {
	for _, workers := range []int{0, 3} {
		specs := make([]Spec, 20)
		for i := range specs {
			specs[i] = spec(fmt.Sprintf("d%02d", i), &counter{subs: []string{"x"}})
		}
		rt, _ := New(specs, func(Event) {}, Options{Workers: workers, InboxSize: 1 << 16})
		mustStart(t, rt)
		var wg sync.WaitGroup
		for g := 0; g < 4; g++ {
			wg.Add(1)
			go func() {
				defer wg.Done()
				for i := 0; i < 200; i++ {
					rt.Dispatch(ev("e", "x", "a"))
					if i%50 == 0 {
						rt.Barrier()
					}
				}
			}()
		}
		wg.Add(1)
		go func() {
			defer wg.Done()
			for i := 0; i < 5; i++ {
				if _, err := rt.SnapshotAll(); err != nil {
					t.Error(err)
				}
			}
		}()
		wg.Wait()
		rt.Barrier()
		mustStop(t, rt)
		for _, h := range rt.Health() {
			if h.Handled != 800 || h.Dropped != 0 {
				t.Fatalf("workers=%d %s handled %d dropped %d", workers, h.ID, h.Handled, h.Dropped)
			}
		}
	}
}

// ---- lifecycle ----

type stuck struct {
	counter
	release chan struct{}
}

func (s *stuck) Handle(Event) []Event { <-s.release; return nil }

func TestStopBoundedWithStuckWorkerAndBlockedProducer(t *testing.T) {
	release := make(chan struct{})
	defer close(release)
	rt, _ := New([]Spec{{ID: "s", Factory: func() (Device, error) {
		return &stuck{counter{subs: []string{"x", "alarm"}}, release}, nil
	}}}, nil, Options{InboxSize: 1, Critical: []string{"alarm"}, StopTimeout: 50 * time.Millisecond})
	mustStart(t, rt)
	rt.Dispatch(ev("1", "x", "a")) // worker gets stuck on this
	blocked := make(chan error, 1)
	go func() { // fills the queue, then blocks on the critical lane holding the producer lock
		for i := 0; i < 3; i++ {
			if err := rt.Dispatch(ev("c", "alarm", "a")); err != nil {
				blocked <- err
				return
			}
		}
		blocked <- nil
	}()
	time.Sleep(20 * time.Millisecond)
	start := time.Now()
	err := rt.Stop()
	if err != ErrFailed {
		t.Fatalf("Stop = %v, want ErrFailed", err)
	}
	if time.Since(start) > time.Second {
		t.Fatal("Stop not bounded")
	}
	select {
	case e := <-blocked:
		if e == nil {
			t.Fatal("blocked producer was not cancelled")
		}
	case <-time.After(time.Second):
		t.Fatal("blocked producer still blocked after Stop")
	}
	if rt.State() != StateFailed || rt.Dispatch(ev("x", "x", "a")) != ErrFailed || rt.Stop() != ErrFailed {
		t.Fatal("failed state not terminal")
	}
	if rt.Barrier() == nil {
		t.Fatal("Barrier accepted on a failed runtime")
	}
}

func TestLifecycleTransitions(t *testing.T) {
	rt, _ := New([]Spec{spec("c", &counter{subs: []string{"x"}})}, nil, Options{})
	if rt.State() != StateNew {
		t.Fatal(rt.State())
	}
	mustStart(t, rt)
	if rt.Start() == nil {
		t.Fatal("second Start accepted")
	}
	mustStop(t, rt)
	if rt.Stop() != nil {
		t.Fatal("Stop after Stop should be a no-op")
	}
	if rt.Dispatch(ev("1", "x", "a")) != ErrNotAccepting {
		t.Fatal("Dispatch accepted after Stop")
	}
	if rt.Status().State != StateStopped {
		t.Fatal(rt.Status().State)
	}
}

// ---- derived routing ----

type relay struct {
	counter
	emitType string
	fan      int
}

func (r *relay) Handle(e Event) []Event {
	var out []Event
	for i := 0; i < max(1, r.fan); i++ {
		o := e
		o.ID = fmt.Sprintf("%s+%d", e.ID, i)
		o.Type = r.emitType
		out = append(out, o)
	}
	return out
}

func TestDerivedRoutingHopsFanoutAndNoSelfDelivery(t *testing.T) {
	var got []string
	mk := func(id string, subs []string, emit string, fan int) Spec {
		return Spec{ID: id, Factory: func() (Device, error) {
			return &relay{counter{subs: subs}, emit, fan}, nil
		}}
	}
	rt, _ := New([]Spec{mk("a", []string{"x"}, "y", 1), mk("b", []string{"y"}, "x", 1)},
		func(e Event) { got = append(got, e.ID) }, Options{MaxHops: 3})
	rt.Dispatch(ev("e", "x", "a"))
	if strings.Join(got, ",") != "e+0,e+0+0,e+0+0+0,e+0+0+0+0" {
		t.Fatalf("derived chain: %v", got)
	}
	// fan-out bound: a cycle where each step multiplies by 10
	var n int
	rt2, _ := New([]Spec{mk("a", []string{"x"}, "y", 10), mk("b", []string{"y"}, "x", 10)},
		func(Event) { n++ }, Options{MaxHops: 10, MaxDerived: 50})
	rt2.Dispatch(ev("e", "x", "a"))
	if n > 600 || rt2.Status().DerivedSuppressed == 0 {
		t.Fatalf("fan-out not bounded: %d emitted, %d suppressed", n, rt2.Status().DerivedSuppressed)
	}
	var m int
	rt3, _ := New([]Spec{mk("self", []string{"x"}, "x", 1)}, func(Event) { m++ }, Options{MaxHops: 5})
	rt3.Dispatch(ev("e", "x", "a"))
	if m != 1 {
		t.Fatalf("self loop: %d emissions", m)
	}
	if err := rt3.Start(); err == nil || !strings.Contains(err.Error(), "sync mode") {
		t.Fatalf("Start with MaxHops should fail: %v", err)
	}
	if _, err := New(nil, nil, Options{MaxHops: -1}); err == nil {
		t.Fatal("negative MaxHops accepted")
	}
}

func TestHealthTracksProgressSeparately(t *testing.T) {
	rt, _ := New([]Spec{spec("c", &counter{subs: []string{"x"}})}, nil, Options{})
	rt.Dispatch(evAt("1", "x", "a", 5))
	h := rt.Health()[0]
	if h.Received != 1 || h.Handled != 1 || h.LastReceived != 5 || h.LastOK != 5 || h.LastOutput != 5 {
		t.Fatalf("health: %+v", h)
	}
}
