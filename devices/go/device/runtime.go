package device

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"regexp"
	"sort"
	"sync"
	"sync/atomic"
	"time"
)

// Spec is one device instance as chosen by the host.
type Spec struct {
	ID      string         // unique instance id: [A-Za-z0-9._-]{1,128}, not "." or ".."
	Entity  string         // optional: only receive events for this entity
	Factory Factory        // creates the device (and recreates it after a panic)
	Config  map[string]any // optional: host config, hashed into DeviceInfo for restore checks
}

// Options configure a runtime. The zero value is usable.
type Options struct {
	// InboxSize is the bounded queue length per goroutine in async mode;
	// default 64. Buffers are allocated up front.
	InboxSize int
	// Workers selects the async layout. 0: one goroutine per device.
	// N > 0: N worker goroutines, each owning a fixed subset of devices.
	Workers int
	// Critical lists event types that are never dropped. They share the
	// ordinary FIFO, so per-device chronology is preserved; when the queue
	// is full the producer waits for space instead of dropping them.
	Critical []string
	// MaxHops enables routing of device outputs into other devices
	// (sync mode only). 0 disables it. A device never receives its own
	// outputs.
	MaxHops int
	// MaxDerived bounds the total number of derived deliveries per
	// external Dispatch or Tick (fan-out bound); default 10000.
	MaxDerived int
	// RestartLimit is the number of panics tolerated before a device is
	// disabled; default 3.
	RestartLimit int
	// StopTimeout bounds Stop in async mode; default 10s.
	StopTimeout time.Duration
}

// Lifecycle states of a runtime.
const (
	StateNew      = "new"      // sync mode; Dispatch runs devices inline
	StateRunning  = "running"  // async mode
	StateStopping = "stopping" // Stop in progress; new work is rejected
	StateStopped  = "stopped"  // terminal
	StateFailed   = "failed"   // Stop timed out; replace the process
)

var (
	// ErrNotAccepting is returned when work is submitted while stopping,
	// stopped or failed.
	ErrNotAccepting = errors.New("runtime is not accepting work")
	// ErrFailed means a worker did not stop in time; the process must be
	// replaced to recover.
	ErrFailed = errors.New("runtime failed: a device did not return; replace the process")
)

// Health is the observable state of one device instance. LastOK is the
// time (event clock) of the last *successful* Handle or Tick; it is what an
// external monitor should check, not a heartbeat.
type Health struct {
	ID           string  `json:"id"`
	Kind         string  `json:"kind"`
	Version      string  `json:"version"`
	Enabled      bool    `json:"enabled"`
	Received     int64   `json:"received"`
	Handled      int64   `json:"handled"`
	Emitted      int64   `json:"emitted"`
	Dropped      int64   `json:"dropped"`
	Queued       int64   `json:"queued"`
	Panics       int64   `json:"panics"`
	LastReceived float64 `json:"last_received"`
	LastOK       float64 `json:"last_ok"`
	LastOutput   float64 `json:"last_output"`
	LastErr      string  `json:"last_error,omitempty"`
}

// Status is the runtime-wide view for supervisors.
type Status struct {
	State             string   `json:"state"`
	Devices           []Health `json:"devices"`
	EmitFailures      int64    `json:"emit_failures"`
	DerivedSuppressed int64    `json:"derived_suppressed"`
}

// DeviceInfo identifies a device instance and its configuration, so that a
// host can refuse to restore state written by different logic or config.
type DeviceInfo struct {
	ID         string `json:"id"`
	Kind       string `json:"kind"`
	Version    string `json:"version"`
	ConfigHash string `json:"config_hash"`
	Stateful   bool   `json:"stateful"`
}

type msgKind int

const (
	msgEvent msgKind = iota
	msgTick
	msgBarrier
	msgSnapshot
	msgStop
)

type msg struct {
	kind msgKind
	slot *slot
	ev   *Event
	now  float64
	done chan struct{}
	snap chan snapResult
}

type snapResult struct {
	data []byte
	err  error
}

// queue is owned by one goroutine: one FIFO for events and ticks, one
// blocking lane for control messages.
type queue struct {
	in   chan msg
	ctrl chan msg
}

type slot struct {
	spec     Spec
	dev      Device
	man      Manifest
	info     DeviceInfo
	q        *queue
	mark     uint64 // recipient de-duplication (guarded by pmu)
	lastSnap []byte
	enabled  atomic.Bool
	received atomic.Int64
	handled  atomic.Int64
	emitted  atomic.Int64
	dropped  atomic.Int64
	panics   atomic.Int64
	lastRecv atomic.Uint64
	lastOK   atomic.Uint64
	lastOut  atomic.Uint64
	mu       sync.Mutex // guards lastErr
	lastErr  string
}

type derived struct {
	ev   Event
	from *slot
}

// Runtime routes events to many devices in one process.
//
// Sync mode (state "new"): Dispatch and Tick run devices in the caller's
// goroutine in a fixed order; deterministic, for replay and tests.
//
// Async mode (after Start): devices run on their own goroutine or a worker
// pool. Producer calls are serialized internally. Every device receives its
// events and ticks in submission order. When a queue is full, an incoming
// ordinary event is dropped and counted (nothing queued is removed or
// reordered); a critical event waits for space. Stop cancels blocked
// producers independently of the producer lock.
//
// Queued work is volatile: a crash loses it. Durability comes from the
// host committing SnapshotAll together with its input cursor (see the
// persist package).
type Runtime struct {
	opts       Options
	slots      []*slot
	byID       map[string]*slot
	route      map[string]map[string][]*slot // type -> entity ("" = any) -> slots
	ticks      []*slot
	critical   map[string]bool
	emit       func(Event)
	emitMu     sync.Mutex
	emitFails  atomic.Int64
	suppressed atomic.Int64
	pmu        sync.Mutex // serializes producer calls
	state      atomic.Value
	quit       chan struct{}
	queues     []*queue
	wg         sync.WaitGroup
	pending    []derived
	markGen    uint64
}

var idPattern = regexp.MustCompile(`^[A-Za-z0-9._-]{1,128}$`)

// ValidID reports whether id is safe as a file name in a state directory.
func ValidID(id string) bool {
	return idPattern.MatchString(id) && id != "." && id != ".."
}

func safeManifest(d Device) (m Manifest, err error) {
	defer func() {
		if p := recover(); p != nil {
			err = fmt.Errorf("manifest panic: %v", p)
		}
	}()
	if d == nil {
		return m, errors.New("factory returned a nil device")
	}
	m = d.Manifest()
	switch {
	case m.Kind == "" || m.Version == "":
		return m, errors.New("manifest needs kind and version")
	case m.SafetyClass != Observe && m.SafetyClass != Advise && m.SafetyClass != Act:
		return m, fmt.Errorf("unknown safety class %q", m.SafetyClass)
	case len(m.Subscribes) == 0 && !m.Tick:
		return m, errors.New("device subscribes to nothing and has no tick: it can never run")
	}
	for _, t := range m.Subscribes {
		if t == "" {
			return m, errors.New("empty subscription")
		}
	}
	return m, nil
}

// HashConfig returns a stable hash of a JSON-encodable config.
func HashConfig(v any) string {
	b, _ := json.Marshal(v) // map keys are sorted by encoding/json
	h := sha256.Sum256(b)
	return hex.EncodeToString(h[:8])
}

// New builds a runtime. emit receives every event produced by any device.
func New(specs []Spec, emit func(Event), opts Options) (*Runtime, error) {
	if opts.InboxSize <= 0 {
		opts.InboxSize = 64
	}
	if opts.RestartLimit <= 0 {
		opts.RestartLimit = 3
	}
	if opts.StopTimeout <= 0 {
		opts.StopTimeout = 10 * time.Second
	}
	if opts.MaxDerived <= 0 {
		opts.MaxDerived = 10000
	}
	if opts.MaxHops < 0 {
		return nil, errors.New("MaxHops must be >= 0")
	}
	r := &Runtime{opts: opts, byID: map[string]*slot{}, critical: map[string]bool{},
		route: map[string]map[string][]*slot{}, emit: emit, quit: make(chan struct{})}
	r.state.Store(StateNew)
	for _, t := range opts.Critical {
		r.critical[t] = true
	}
	for _, sp := range specs {
		if !ValidID(sp.ID) {
			return nil, fmt.Errorf("invalid device id %q (allowed: [A-Za-z0-9._-], 1-128 chars)", sp.ID)
		}
		if sp.Factory == nil {
			return nil, fmt.Errorf("%s: missing Factory", sp.ID)
		}
		if _, dup := r.byID[sp.ID]; dup {
			return nil, fmt.Errorf("duplicate device id %q", sp.ID)
		}
		d, err := safeFactory(sp.Factory)
		if err != nil {
			return nil, fmt.Errorf("%s: %w", sp.ID, err)
		}
		man, err := safeManifest(d)
		if err != nil {
			return nil, fmt.Errorf("%s: %w", sp.ID, err)
		}
		s := &slot{spec: sp, dev: d, man: man, info: DeviceInfo{ID: sp.ID, Kind: man.Kind,
			Version: man.Version, Stateful: man.Stateful,
			ConfigHash: HashConfig(map[string]any{"entity": sp.Entity, "config": sp.Config,
				"params": man.Params, "subscribes": man.Subscribes})}}
		s.enabled.Store(true)
		r.slots = append(r.slots, s)
		r.byID[sp.ID] = s
		seen := map[string]bool{}
		for _, t := range man.Subscribes {
			if seen[t] {
				continue
			}
			seen[t] = true
			if r.route[t] == nil {
				r.route[t] = map[string][]*slot{}
			}
			r.route[t][sp.Entity] = append(r.route[t][sp.Entity], s)
		}
		if man.Tick {
			r.ticks = append(r.ticks, s)
		}
	}
	return r, nil
}

// State returns the lifecycle state.
func (r *Runtime) State() string { return r.state.Load().(string) }

func (r *Runtime) accepting() error {
	switch r.State() {
	case StateNew, StateRunning:
		return nil
	case StateFailed:
		return ErrFailed
	default:
		return ErrNotAccepting
	}
}

// Devices describes every configured device instance, sorted by id.
func (r *Runtime) Devices() []DeviceInfo {
	out := make([]DeviceInfo, 0, len(r.slots))
	for _, s := range r.slots {
		out = append(out, s.info)
	}
	sort.Slice(out, func(i, j int) bool { return out[i].ID < out[j].ID })
	return out
}

// Start switches to async mode (see Options.Workers). Derived routing is
// sync-only, so Start fails when MaxHops > 0.
func (r *Runtime) Start() error {
	r.pmu.Lock()
	defer r.pmu.Unlock()
	if r.State() != StateNew {
		return fmt.Errorf("cannot start from state %q", r.State())
	}
	if r.opts.MaxHops > 0 {
		return errors.New("MaxHops (derived routing) is only supported in sync mode")
	}
	if r.opts.Workers > 0 {
		n := r.opts.Workers
		if n > len(r.slots) {
			n = len(r.slots)
		}
		for i := 0; i < n; i++ {
			r.queues = append(r.queues, &queue{in: make(chan msg, r.opts.InboxSize), ctrl: make(chan msg)})
		}
		for i, s := range r.slots {
			s.q = r.queues[i%n]
		}
	} else {
		for _, s := range r.slots {
			s.q = &queue{in: make(chan msg, r.opts.InboxSize), ctrl: make(chan msg)}
			r.queues = append(r.queues, s.q)
		}
	}
	for _, q := range r.queues {
		r.wg.Add(1)
		go r.loop(q)
	}
	r.state.Store(StateRunning)
	return nil
}

// loop processes the FIFO; a control message is handled only after the
// FIFO is drained, so Barrier and snapshots see everything submitted
// before them.
func (r *Runtime) loop(q *queue) {
	defer r.wg.Done()
	for {
		select {
		case m := <-q.in:
			r.process(m.slot, m)
		case c := <-q.ctrl:
			r.drain(q)
			switch c.kind {
			case msgStop:
				close(c.done)
				return
			case msgBarrier:
				close(c.done)
			default:
				r.process(c.slot, c)
			}
		}
	}
}

func (r *Runtime) drain(q *queue) {
	for {
		select {
		case m := <-q.in:
			r.process(m.slot, m)
		default:
			return
		}
	}
}

// Stop rejects new work, unblocks waiting producers, drains queues and
// stops workers within StopTimeout. It does not take the producer lock, so
// a producer blocked on a full critical queue cannot prevent it. If a
// worker does not stop in time the runtime becomes "failed" (terminal):
// recovery requires replacing the process. Repeated Stop is safe.
func (r *Runtime) Stop() error {
	switch r.State() {
	case StateNew:
		r.state.Store(StateStopped)
		return nil
	case StateStopped:
		return nil
	case StateFailed:
		return ErrFailed
	case StateStopping:
		return errors.New("stop already in progress")
	}
	r.state.Store(StateStopping)
	close(r.quit)
	deadline := time.After(r.opts.StopTimeout)
	for _, q := range r.queues {
		d := make(chan struct{})
		select {
		case q.ctrl <- msg{kind: msgStop, done: d}:
		case <-deadline:
			r.state.Store(StateFailed)
			return ErrFailed
		}
		select {
		case <-d:
		case <-deadline:
			r.state.Store(StateFailed)
			return ErrFailed
		}
	}
	r.wg.Wait()
	r.state.Store(StateStopped)
	return nil
}

func (r *Runtime) targets(ev Event) []*slot {
	r.markGen++
	var out []*slot
	add := func(ss []*slot) {
		for _, s := range ss {
			if s.mark != r.markGen {
				s.mark = r.markGen
				out = append(out, s)
			}
		}
	}
	for _, t := range []string{ev.Type, "*"} {
		byEnt := r.route[t]
		if byEnt == nil {
			continue
		}
		add(byEnt[""])
		if ev.Entity != "" {
			add(byEnt[ev.Entity])
		}
	}
	return out
}

// Dispatch delivers one event to every subscribed, enabled device (each at
// most once).
func (r *Runtime) Dispatch(ev Event) error {
	r.pmu.Lock()
	defer r.pmu.Unlock()
	if err := r.accepting(); err != nil {
		return err
	}
	if err := r.dispatch(ev, nil); err != nil {
		return err
	}
	return r.routeDerived()
}

func (r *Runtime) dispatch(ev Event, from *slot) error {
	p := &ev // shared read-only by all receivers
	for _, s := range r.targets(ev) {
		if s == from {
			continue
		}
		if err := r.deliver(s, msg{kind: msgEvent, slot: s, ev: p}); err != nil {
			return err
		}
	}
	return nil
}

// routeDerived feeds sync-mode outputs to other devices wave by wave, up to
// MaxHops waves and MaxDerived deliveries in total.
func (r *Runtime) routeDerived() error {
	if r.State() != StateNew || r.opts.MaxHops == 0 {
		r.pending = nil
		return nil
	}
	budget := r.opts.MaxDerived
	for hop := 1; hop <= r.opts.MaxHops && len(r.pending) > 0; hop++ {
		wave := r.pending
		r.pending = nil
		for i, d := range wave {
			n := 0
			for _, s := range r.targets(d.ev) {
				if s != d.from {
					n++
				}
			}
			if n > budget {
				r.suppressed.Add(int64(len(wave) - i))
				r.pending = nil
				return nil
			}
			budget -= n
			if err := r.dispatch(d.ev, d.from); err != nil {
				return err
			}
		}
	}
	r.suppressed.Add(int64(len(r.pending))) // beyond MaxHops: emitted, not routed
	r.pending = nil
	return nil
}

// Tick delivers a periodic tick to devices that asked for one.
func (r *Runtime) Tick(now float64) error {
	r.pmu.Lock()
	defer r.pmu.Unlock()
	if err := r.accepting(); err != nil {
		return err
	}
	for _, s := range r.ticks {
		if err := r.deliver(s, msg{kind: msgTick, slot: s, now: now}); err != nil {
			return err
		}
	}
	return r.routeDerived()
}

func (r *Runtime) deliver(s *slot, m msg) error {
	if !s.enabled.Load() {
		return nil
	}
	if m.kind == msgEvent {
		s.received.Add(1)
		s.lastRecv.Store(f2u(m.ev.Arrival()))
	}
	if r.State() == StateNew {
		r.process(s, m)
		return nil
	}
	if m.kind == msgEvent && !r.critical[m.ev.Type] {
		select {
		case s.q.in <- m:
		default: // full: drop the incoming observation, keep order
			s.dropped.Add(1)
		}
		return nil
	}
	select { // critical events and ticks wait for space
	case s.q.in <- m:
		return nil
	case <-r.quit:
		return ErrNotAccepting
	}
}

// Barrier waits until every device has processed everything submitted
// before the call. It returns early with an error if the runtime stops.
func (r *Runtime) Barrier() error {
	r.pmu.Lock()
	defer r.pmu.Unlock()
	return r.barrier()
}

func (r *Runtime) barrier() error {
	if r.State() == StateNew {
		return nil
	}
	if err := r.accepting(); err != nil {
		return err
	}
	for _, q := range r.queues {
		d := make(chan struct{})
		select {
		case q.ctrl <- msg{kind: msgBarrier, done: d}:
		case <-r.quit:
			return ErrNotAccepting
		}
		select {
		case <-d:
		case <-r.quit:
			return ErrNotAccepting
		}
	}
	return nil
}

func (r *Runtime) process(s *slot, m msg) {
	if m.kind == msgSnapshot {
		m.snap <- r.snapshot(s)
		return
	}
	if !s.enabled.Load() {
		return
	}
	out, ok := r.safeCall(s, m)
	if !ok {
		return
	}
	at := m.now
	if m.kind == msgEvent {
		s.handled.Add(1)
		at = m.ev.Arrival()
	}
	s.lastOK.Store(f2u(at))
	if len(out) == 0 {
		return
	}
	s.emitted.Add(int64(len(out)))
	s.lastOut.Store(f2u(at))
	if r.State() == StateNew && r.opts.MaxHops > 0 {
		for _, e := range out {
			r.pending = append(r.pending, derived{e, s})
		}
	}
	if r.emit != nil {
		r.safeEmit(out)
	}
}

// safeEmit isolates the host callback: a panicking callback is counted.
func (r *Runtime) safeEmit(out []Event) {
	r.emitMu.Lock()
	defer r.emitMu.Unlock()
	for _, e := range out {
		func() {
			defer func() {
				if p := recover(); p != nil {
					r.emitFails.Add(1)
				}
			}()
			r.emit(e)
		}()
	}
}

// EmitFailures counts host emit callbacks that panicked.
func (r *Runtime) EmitFailures() int64 { return r.emitFails.Load() }

func (r *Runtime) snapshot(s *slot) (res snapResult) {
	if !s.enabled.Load() {
		return snapResult{s.lastSnap, nil} // keep the last good snapshot
	}
	defer func() {
		if p := recover(); p != nil {
			res = snapResult{nil, fmt.Errorf("snapshot panic: %v", p)}
		}
	}()
	data, err := s.dev.Snapshot()
	if err == nil {
		s.lastSnap = data
	}
	return snapResult{data, err}
}

// SnapshotAll returns the state of every stateful device at one consistent
// point: no producer call can interleave, and in async mode every queue is
// drained first. Commit it together with the host's input cursor.
func (r *Runtime) SnapshotAll() (map[string][]byte, error) {
	r.pmu.Lock()
	defer r.pmu.Unlock()
	if err := r.barrier(); err != nil {
		return nil, err
	}
	out := map[string][]byte{}
	for _, s := range r.slots {
		if !s.man.Stateful {
			continue
		}
		var sr snapResult
		if r.State() == StateNew {
			sr = r.snapshot(s)
		} else {
			res := make(chan snapResult, 1)
			select {
			case s.q.ctrl <- msg{kind: msgSnapshot, slot: s, snap: res}:
			case <-r.quit:
				return nil, ErrNotAccepting
			}
			select {
			case sr = <-res:
			case <-r.quit:
				return nil, ErrNotAccepting
			}
		}
		if sr.err != nil {
			return nil, fmt.Errorf("%s: %w", s.spec.ID, sr.err)
		}
		if sr.data != nil {
			out[s.spec.ID] = sr.data
		}
	}
	return out, nil
}

// RestoreStates loads per-device state before Start. Unknown ids are an
// error; devices without an entry start fresh.
func (r *Runtime) RestoreStates(states map[string][]byte) error {
	r.pmu.Lock()
	defer r.pmu.Unlock()
	if r.State() != StateNew {
		return errors.New("restore before Start")
	}
	ids := make([]string, 0, len(states))
	for id := range states {
		ids = append(ids, id)
	}
	sort.Strings(ids)
	for _, id := range ids {
		s, ok := r.byID[id]
		if !ok {
			return fmt.Errorf("state for unknown device %q", id)
		}
		if err := safeRestore(s.dev, states[id]); err != nil {
			return fmt.Errorf("%s: %w", id, err)
		}
		s.lastSnap = states[id]
	}
	return nil
}

func safeFactory(f Factory) (d Device, err error) {
	defer func() {
		if p := recover(); p != nil {
			d, err = nil, fmt.Errorf("factory panic: %v", p)
		}
	}()
	return f()
}

func safeRestore(d Device, b []byte) (err error) {
	defer func() {
		if p := recover(); p != nil {
			err = fmt.Errorf("restore panic: %v", p)
		}
	}()
	return d.Restore(b)
}

// safeCall isolates panics in Handle/Tick: the device is rebuilt from its
// last snapshot, or disabled after RestartLimit panics or a failed rebuild.
func (r *Runtime) safeCall(s *slot, m msg) (out []Event, ok bool) {
	defer func() {
		if p := recover(); p != nil {
			out, ok = nil, false
			n := s.panics.Add(1)
			s.setErr(fmt.Sprintf("panic: %v", p))
			if n >= int64(r.opts.RestartLimit) {
				s.enabled.Store(false)
				return
			}
			d, err := safeFactory(s.spec.Factory)
			if err == nil && s.lastSnap != nil {
				err = safeRestore(d, s.lastSnap)
			}
			if err != nil {
				s.setErr(fmt.Sprintf("restart failed: %v", err))
				s.enabled.Store(false)
				return
			}
			s.dev = d
		}
	}()
	if m.kind == msgTick {
		return s.dev.Tick(m.now), true
	}
	return s.dev.Handle(*m.ev), true
}

func (s *slot) setErr(e string) {
	s.mu.Lock()
	s.lastErr = e
	s.mu.Unlock()
}

// Health returns one entry per device, sorted by id.
func (r *Runtime) Health() []Health {
	out := make([]Health, 0, len(r.slots))
	for _, s := range r.slots {
		s.mu.Lock()
		le := s.lastErr
		s.mu.Unlock()
		h := Health{
			ID: s.spec.ID, Kind: s.man.Kind, Version: s.man.Version, Enabled: s.enabled.Load(),
			Received: s.received.Load(), Handled: s.handled.Load(), Emitted: s.emitted.Load(),
			Dropped: s.dropped.Load(), Panics: s.panics.Load(),
			LastReceived: u2f(s.lastRecv.Load()), LastOK: u2f(s.lastOK.Load()),
			LastOutput: u2f(s.lastOut.Load()), LastErr: le,
		}
		h.Queued = h.Received - h.Handled - h.Dropped
		if h.Queued < 0 || !h.Enabled {
			h.Queued = 0
		}
		out = append(out, h)
	}
	sort.Slice(out, func(i, j int) bool { return out[i].ID < out[j].ID })
	return out
}

// Status returns the runtime-wide view for supervisors.
func (r *Runtime) Status() Status {
	return Status{State: r.State(), Devices: r.Health(),
		EmitFailures: r.EmitFailures(), DerivedSuppressed: r.suppressed.Load()}
}
