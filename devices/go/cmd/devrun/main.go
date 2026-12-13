// Command devrun runs the devices of a host config over a JSON Lines event
// stream and writes every emitted event to stdout.
//
// Replay (default): deterministic sync mode. Ticks run on the event clock
// every -tick seconds from -start (default: first event) through -end
// (default: last event + one tick), so an outage at the very end is still
// detected. Input must be sorted by arrival time.
//
// Restart-first: with -state DIR, devrun commits a generation (every
// stateful device's snapshot together with the input cursor) every
// -checkpoint-every events and at the end. With -resume it restores the
// newest verified generation (falling back to an older one if the newest
// is damaged, failing closed if none verifies), honours the desired state
// in the config (disabled devices keep their state, retired devices never
// come back), skips input already consumed, and continues. Output emitted
// after the last commit is re-emitted on resume with the same ids
// (at-least-once); consumers de-duplicate by (source, id).
//
// With -outbox FILE, escalations are appended to a durable outbox before
// each commit, so a consumer that is unavailable (no model quota, no agent
// session) finds them on its next invocation; see `devoutbox`.
//
// Live (-live): ticks run on the wall clock so a silent stream is still
// noticed; on resume, the downtime since the last committed tick is
// reported as a runtime_gap event rather than silently skipped. Intended
// for supervised testing, not deployment.
package main

import (
	"bufio"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"math"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"time"

	dev "github.com/Mizumawari/noogenesis/devices/go/device"
	"github.com/Mizumawari/noogenesis/devices/go/persist"
	"github.com/Mizumawari/noogenesis/devices/go/samples"
)

type hostConfig struct {
	Devices       []samples.Config `json:"devices"`
	InboxSize     int              `json:"inbox_size"`
	Workers       int              `json:"workers"`
	RestartLimit  int              `json:"restart_limit"`
	CriticalTypes []string         `json:"critical_types"`
	MaxHops       int              `json:"max_hops"`
	MaxDerived    int              `json:"max_derived"`
}

type flags struct {
	cfg, health, state, outbox string
	tick, start, end           float64
	async, live, resume        bool
	every, keep, outboxLimit   int
	crashAfter                 int64            // tests: stop abruptly (in-process) after N events
	crashAt                    string           // tests: SIGKILL self at a commit stage, e.g. "after-generation:2"
	wallNow                    func() time.Time // tests: injectable clock
}

// Report describes what a (re)start did; written to stderr as JSON.
type Report struct {
	Resumed       bool     `json:"resumed"`
	Generation    int64    `json:"generation"`
	FellBack      bool     `json:"fell_back"`
	Problems      []string `json:"problems,omitempty"`
	Restored      []string `json:"restored,omitempty"`
	Reset         []string `json:"reset,omitempty"`
	Carried       []string `json:"carried_disabled,omitempty"`
	Retired       []string `json:"retired,omitempty"`
	SkippedEvents int64    `json:"skipped_events"`
	Restarts      int64    `json:"restarts"`
	Committed     int64    `json:"committed_generation"`
	Commits       int      `json:"commits"`
	OutboxSeq     int64    `json:"outbox_seq,omitempty"`
	Outbox        struct {
		Added      int `json:"added"`
		Duplicates int `json:"duplicates"`
		Conflicts  int `json:"conflicts"`
		Rejected   int `json:"rejected"`
	} `json:"outbox"`
	DowntimeSec float64 `json:"downtime_seconds,omitempty"`
}

var errCrash = errors.New("simulated crash")

func main() {
	var f flags
	flag.StringVar(&f.cfg, "config", "", "host config JSON (required)")
	flag.Float64Var(&f.tick, "tick", 15, "tick interval in seconds; 0 disables ticks")
	flag.Float64Var(&f.start, "start", math.NaN(), "replay: tick grid origin (default: first event)")
	flag.Float64Var(&f.end, "end", math.NaN(), "replay: tick through this time (default: last event + tick)")
	flag.StringVar(&f.state, "state", "", "directory for committed generations")
	flag.BoolVar(&f.resume, "resume", false, "restore from -state and continue the input after its cursor")
	flag.IntVar(&f.every, "checkpoint-every", 0, "commit a generation every N input events (0: only at the end)")
	flag.IntVar(&f.keep, "keep", 3, "generations to retain")
	flag.StringVar(&f.outbox, "outbox", "", "append escalations to this durable outbox")
	flag.IntVar(&f.outboxLimit, "outbox-limit", 0, "reject escalations beyond this many pending (0: no limit)")
	flag.StringVar(&f.crashAt, "crash-at", "", "testing only: SIGKILL this process at a commit stage (after-outbox|after-generation|after-commit):N or event:K")
	flag.StringVar(&f.health, "health", "", "write final status JSON here (default stderr)")
	flag.BoolVar(&f.async, "async", false, "run devices on goroutines (non-deterministic order)")
	flag.BoolVar(&f.live, "live", false, "tick on the wall clock instead of the event clock")
	flag.Parse()
	f.wallNow = time.Now
	if err := run(f, os.Stdin, os.Stdout, os.Stderr); err != nil {
		fmt.Fprintln(os.Stderr, "devrun:", err)
		os.Exit(1)
	}
}

type host struct {
	f        flags
	rt       *dev.Runtime
	infos    []dev.DeviceInfo
	carried  map[string]persist.DeviceRecord
	carriedS map[string][]byte
	retired  map[string]bool
	gen      int64
	restarts int64
	cursor   persist.Cursor
	pending  []persist.Entry
	outbox   *persist.Outbox
	report   Report
	commits  int
	flush    func() error // delivers buffered output before a commit
}

func run(f flags, in io.Reader, stdout, stderr io.Writer) error {
	if f.cfg == "" {
		return fmt.Errorf("-config is required (kinds: %v)", samples.Kinds())
	}
	if f.resume && f.state == "" {
		return errors.New("-resume needs -state")
	}
	if f.wallNow == nil {
		f.wallNow = time.Now
	}
	raw, err := os.ReadFile(f.cfg)
	if err != nil {
		return err
	}
	var hc hostConfig
	if err := json.Unmarshal(raw, &hc); err != nil {
		return err
	}
	h := &host{f: f, carried: map[string]persist.DeviceRecord{}, carriedS: map[string][]byte{},
		retired: map[string]bool{}}
	if f.state != "" {
		if err := os.MkdirAll(f.state, 0o700); err != nil {
			return err
		}
		unlock, err := persist.Lock(filepath.Join(f.state, "LOCK"))
		if err != nil {
			return fmt.Errorf("state directory: %w", err)
		}
		defer unlock()
		if _, err := os.Stat(filepath.Join(f.state, "COMMITS")); errors.Is(err, os.ErrNotExist) {
			ents, _ := os.ReadDir(f.state)
			for _, e := range ents {
				if strings.HasPrefix(e.Name(), "gen-") {
					return errors.New("state directory has generations but no COMMITS log (failing closed)")
				}
			}
			if err := persist.Init(f.state); err != nil {
				return err
			}
		}
	}
	if f.outbox != "" {
		// Two locks: FILE.producer.lock is held for the process lifetime
		// (non-blocking; a second producer on the same outbox is refused,
		// even with a different state directory) and is never taken by
		// devoutbox. FILE.lock is taken only around each append in
		// commit(), so a consumer can ack or compact while we run.
		unlock, err := persist.Lock(f.outbox + ".producer.lock")
		if err != nil {
			return fmt.Errorf("outbox producer: %w", err)
		}
		defer unlock()
		h.outbox = &persist.Outbox{Path: f.outbox, AcksPath: f.outbox + ".acks", Limit: f.outboxLimit}
	}

	// Desired state from config.
	desired := map[string]string{}
	var specs []dev.Spec
	for _, c := range hc.Devices {
		st, err := c.Desired()
		if err != nil {
			return err
		}
		desired[c.ID] = st
		switch st {
		case "retired":
			h.retired[c.ID] = true
		case "enabled":
			sp, err := c.Spec()
			if err != nil {
				return err
			}
			specs = append(specs, sp)
		}
	}

	// Load committed state (restart-first).
	var loaded *persist.Loaded
	if f.state != "" {
		l, err := persist.Load(f.state)
		switch {
		case errors.Is(err, persist.ErrNoState):
		case err != nil:
			return err // fail closed
		case !f.resume:
			return fmt.Errorf("%s already holds generation %d; use -resume or a new directory",
				f.state, l.Manifest.Generation)
		default:
			loaded = l
		}
	}
	if loaded != nil {
		m := loaded.Manifest
		for _, id := range m.Retired {
			h.retired[id] = true
		}
		for _, sp := range specs {
			if h.retired[sp.ID] {
				return fmt.Errorf("device %q is retired and must not be resurrected; use a new id", sp.ID)
			}
		}
		h.gen, h.restarts, h.cursor = m.Generation, m.Restarts+1, m.Cursor
		h.report = Report{Resumed: true, Generation: m.Generation, FellBack: loaded.FellBack,
			Problems: loaded.Problems, Restarts: h.restarts}
	}

	w := bufio.NewWriter(stdout)
	enc := json.NewEncoder(w)
	var writeErr error
	rt, err := dev.New(specs, func(e dev.Event) {
		if writeErr == nil {
			writeErr = enc.Encode(e)
		}
		if h.outbox != nil && e.Type == "escalation" {
			b, _ := json.Marshal(e)
			ttl := 0.0
			if e.TTL != nil {
				ttl = *e.TTL
			}
			h.pending = append(h.pending, persist.Entry{Key: persist.KeyFor(e.Source, e.ID),
				At: e.Arrival(), TTL: ttl, Event: b})
		}
	}, dev.Options{InboxSize: hc.InboxSize, Workers: hc.Workers, RestartLimit: hc.RestartLimit,
		Critical: hc.CriticalTypes, MaxHops: hc.MaxHops, MaxDerived: hc.MaxDerived})
	if err != nil {
		return err
	}
	h.rt, h.infos = rt, rt.Devices()
	h.flush = func() error {
		if writeErr != nil {
			return fmt.Errorf("writing output: %w", writeErr)
		}
		return w.Flush()
	}

	if loaded != nil {
		recs := map[string]persist.DeviceRecord{}
		for _, d := range loaded.Manifest.Devices {
			recs[d.ID] = d
		}
		restore := map[string][]byte{}
		for _, info := range h.infos {
			rec, ok := recs[info.ID]
			data, has := loaded.States[info.ID]
			switch {
			case !ok || !has:
			case rec.Kind == info.Kind && rec.Version == info.Version && rec.ConfigHash == info.ConfigHash:
				restore[info.ID] = data
				h.report.Restored = append(h.report.Restored, info.ID)
			default:
				h.report.Reset = append(h.report.Reset, fmt.Sprintf("%s: %s %s/%s -> %s %s/%s",
					info.ID, rec.Kind, rec.Version, rec.ConfigHash, info.Kind, info.Version, info.ConfigHash))
			}
		}
		for id, st := range desired {
			if st == "disabled" {
				if rec, ok := recs[id]; ok {
					rec.State = "disabled"
					h.carried[id] = rec
					if data, ok := loaded.States[id]; ok {
						h.carriedS[id] = data
					}
					h.report.Carried = append(h.report.Carried, id)
				}
			}
		}
		if err := rt.RestoreStates(restore); err != nil {
			return err
		}
	}
	for id := range h.retired {
		h.report.Retired = append(h.report.Retired, id)
	}
	sort.Strings(h.report.Retired)

	if f.async {
		if err := rt.Start(); err != nil {
			return err
		}
	}
	if f.live {
		err = h.live(in, w, enc, &writeErr)
	} else {
		err = h.replay(in)
	}
	if errors.Is(err, errCrash) {
		_ = w.Flush()
		return err // abrupt: no commit, no graceful stop
	}
	if err != nil {
		return err
	}
	if err := rt.Barrier(); err != nil {
		return err
	}
	if err := h.commit(); err != nil {
		return err
	}
	if err := rt.Stop(); err != nil {
		return err
	}
	if writeErr != nil {
		return fmt.Errorf("writing output: %w", writeErr)
	}
	if err := w.Flush(); err != nil {
		return fmt.Errorf("writing output: %w", err)
	}
	if n := rt.EmitFailures(); n > 0 {
		return fmt.Errorf("%d emit callbacks failed", n)
	}
	out := stderr
	if f.health != "" {
		hf, err := os.Create(f.health)
		if err != nil {
			return err
		}
		defer hf.Close()
		out = hf
	}
	he := json.NewEncoder(out)
	he.SetIndent("", "  ")
	return he.Encode(map[string]any{"report": h.report, "status": rt.Status()})
}

// outboxLockWait bounds how long an append waits for a consumer's ack or
// compact to release the outbox lock.
const outboxLockWait = 10 * time.Second

// appendOutbox appends pending escalations holding the outbox lock only for
// the duration of the append.
func (h *host) appendOutbox() (persist.AppendResult, error) {
	unlock, err := persist.LockWait(h.outbox.Path+".lock", outboxLockWait)
	if err != nil {
		return persist.AppendResult{}, fmt.Errorf("outbox: %w", err)
	}
	defer unlock()
	now := h.cursor.LastArrival
	if h.f.live && h.cursor.WallLastTick > now {
		now = h.cursor.WallLastTick
	}
	return h.outbox.Append(h.pending, now)
}

// commit appends pending escalations to the outbox, then writes a new
// generation (states + cursor) and makes it current.
func (h *host) commit() error {
	if h.f.state == "" {
		// No generation to write, but a configured outbox must still
		// receive pending escalations instead of silently dropping them.
		if h.outbox != nil && len(h.pending) > 0 {
			if err := h.flush(); err != nil {
				return err
			}
			res, err := h.appendOutbox()
			if err != nil {
				return err
			}
			h.report.Outbox.Added += res.Added
			h.report.Outbox.Duplicates += res.Duplicates
			h.report.Outbox.Conflicts += res.Conflicts
			h.report.Outbox.Rejected += res.Rejected
			h.pending = nil
		}
		return nil
	}
	states, err := h.rt.SnapshotAll()
	if err != nil {
		return err
	}
	// Everything emitted up to this point is handed to stdout before the
	// cursor moves past it; otherwise a kill after the commit would lose
	// output that a replay will not re-emit.
	if err := h.flush(); err != nil {
		return err
	}
	var seq int64
	h.commits++
	if h.outbox != nil {
		res, err := h.appendOutbox()
		if err != nil {
			return err
		}
		seq = res.Seq
		h.report.Outbox.Added += res.Added
		h.report.Outbox.Duplicates += res.Duplicates
		h.report.Outbox.Conflicts += res.Conflicts
		h.report.Outbox.Rejected += res.Rejected
		h.pending = nil
	}
	h.crashPoint("after-outbox", h.commits)
	var recs []persist.DeviceRecord
	for _, info := range h.infos {
		recs = append(recs, persist.DeviceRecord{ID: info.ID, Kind: info.Kind,
			Version: info.Version, ConfigHash: info.ConfigHash, State: "enabled"})
	}
	ids := make([]string, 0, len(h.carried))
	for id := range h.carried {
		ids = append(ids, id)
	}
	sort.Strings(ids)
	for _, id := range ids {
		recs = append(recs, h.carried[id])
		if data, ok := h.carriedS[id]; ok {
			states[id] = data
		}
	}
	var retired []string
	for id := range h.retired {
		retired = append(retired, id)
	}
	next := persist.NextGeneration(h.f.state)
	if next <= h.gen {
		next = h.gen + 1
	}
	m := persist.Manifest{Generation: next, Previous: h.gen,
		CreatedAt: float64(h.f.wallNow().UnixNano()) / 1e9, Cursor: h.cursor,
		Devices: recs, Retired: retired, Restarts: h.restarts, OutboxSeq: seq}
	sum, err := persist.WriteGeneration(h.f.state, &m, states)
	if err != nil {
		return err
	}
	h.crashPoint("after-generation", h.commits)
	if err := persist.AppendCommit(h.f.state, m, sum); err != nil {
		return err
	}
	h.crashPoint("after-commit", h.commits)
	if err := persist.Prune(h.f.state, h.f.keep); err != nil {
		return err
	}
	h.gen = m.Generation
	h.report.Committed, h.report.OutboxSeq, h.report.Commits = h.gen, seq, h.commits
	return nil
}

// crashPoint kills this process with SIGKILL at a named stage when
// -crash-at asks for it. Testing only: it gives real process-kill evidence
// at controlled boundaries (no deferred cleanup, no buffered output).
func (h *host) crashPoint(stage string, n int) {
	if h.f.crashAt == "" {
		return
	}
	var k int
	parts := strings.SplitN(h.f.crashAt, ":", 2)
	if len(parts) != 2 || parts[0] != stage {
		return
	}
	if _, err := fmt.Sscan(parts[1], &k); err != nil || k != n {
		return
	}
	killSelf()
}

func scanner(in io.Reader) *bufio.Scanner {
	sc := bufio.NewScanner(in)
	sc.Buffer(make([]byte, 1<<20), 1<<24)
	return sc
}

func (h *host) replay(in io.Reader) error {
	f, c := h.f, &h.cursor
	if !c.TicksStarted && !math.IsNaN(f.start) && f.tick > 0 {
		c.NextTick, c.TicksStarted = f.start+f.tick, true
	}
	sc := scanner(in)
	var n int64
	line := 0
	last := c.LastArrival
	for sc.Scan() {
		line++
		b := sc.Bytes()
		if len(b) == 0 {
			continue
		}
		ev, err := dev.ParseEvent(b)
		if err != nil {
			return fmt.Errorf("line %d: %w", line, err)
		}
		n++
		if n <= c.Events { // already consumed before the restart
			if n == c.Events && (ev.ID != c.LastID || ev.Source != c.LastSource) {
				return fmt.Errorf("input does not match the committed cursor at event %d (have %s/%s, want %s/%s)",
					n, ev.Source, ev.ID, c.LastSource, c.LastID)
			}
			h.report.SkippedEvents++
			continue
		}
		if n > 1 && ev.Arrival() < last {
			return fmt.Errorf("line %d: arrival %.3f before previous %.3f; sort input by arrival first",
				line, ev.Arrival(), last)
		}
		if f.tick > 0 {
			if !c.TicksStarted {
				c.NextTick, c.TicksStarted = ev.Arrival()+f.tick, true
			}
			for ev.Arrival() >= c.NextTick {
				if err := h.rt.Tick(c.NextTick); err != nil {
					return err
				}
				c.NextTick += f.tick
			}
		}
		if err := h.rt.Dispatch(ev); err != nil {
			return err
		}
		last = ev.Arrival()
		c.Events, c.LastID, c.LastSource, c.LastArrival = n, ev.ID, ev.Source, last
		if f.crashAfter > 0 && n >= f.crashAfter {
			return errCrash
		}
		h.crashPoint("event", int(n))
		if f.every > 0 && n%int64(f.every) == 0 {
			if err := h.commit(); err != nil {
				return err
			}
		}
	}
	if err := sc.Err(); err != nil {
		return err
	}
	if n < c.Events {
		return fmt.Errorf("input has %d events but the cursor is at %d", n, c.Events)
	}
	if f.tick > 0 && c.TicksStarted {
		stop := last + f.tick
		if !math.IsNaN(f.end) {
			stop = f.end
		}
		for c.NextTick <= stop {
			if err := h.rt.Tick(c.NextTick); err != nil {
				return err
			}
			c.NextTick += f.tick
		}
	}
	return nil
}

func (h *host) live(in io.Reader, w *bufio.Writer, enc *json.Encoder, writeErr *error) error {
	f := h.f
	if f.tick <= 0 {
		return errors.New("-live needs -tick > 0")
	}
	now := float64(f.wallNow().UnixNano()) / 1e9
	if h.report.Resumed && h.cursor.WallLastTick > 0 {
		down := now - h.cursor.WallLastTick
		if down > 2*f.tick {
			h.report.DowntimeSec = down
			gap := dev.Event{ID: fmt.Sprintf("runtime-gap-%d", h.restarts), Source: "devrun",
				ObservedAt: now, Type: "runtime_gap", Entity: "runtime", Magnitude: 1, Confidence: 1,
				EvidenceRef: fmt.Sprintf("from=%.3f;to=%.3f;downtime_seconds=%.1f",
					h.cursor.WallLastTick, now, down),
				Sensitivity: "public", Tags: []string{"health", "not_observed"}, Schema: dev.SchemaVersion}
			if *writeErr == nil {
				*writeErr = enc.Encode(gap)
			}
		}
	}
	h.cursor.WallLastTick = now // alive from here on
	type item struct {
		ev  dev.Event
		err error
	}
	lines := make(chan item, 1024)
	go func() {
		defer close(lines)
		sc := scanner(in)
		n := 0
		for sc.Scan() {
			n++
			if len(sc.Bytes()) == 0 {
				continue
			}
			ev, err := dev.ParseEvent(sc.Bytes())
			if err != nil {
				err = fmt.Errorf("line %d: %w", n, err)
			}
			lines <- item{ev, err}
		}
		if err := sc.Err(); err != nil {
			lines <- item{err: err}
		}
	}()
	t := time.NewTicker(time.Duration(f.tick * float64(time.Second)))
	defer t.Stop()
	var n int64
	for {
		select {
		case it, ok := <-lines:
			if !ok {
				return nil
			}
			if it.err != nil {
				return it.err
			}
			if err := h.rt.Dispatch(it.ev); err != nil {
				return err
			}
			n++
			h.cursor.Events++
			h.cursor.LastID, h.cursor.LastSource, h.cursor.LastArrival = it.ev.ID, it.ev.Source, it.ev.Arrival()
			if f.every > 0 && n%int64(f.every) == 0 {
				if err := h.commit(); err != nil {
					return err
				}
			}
		case <-t.C:
			ts := float64(f.wallNow().UnixNano()) / 1e9
			if err := h.rt.Tick(ts); err != nil {
				return err
			}
			h.cursor.WallLastTick = ts
			if len(h.pending) > 0 {
				if err := h.commit(); err != nil {
					return err
				}
			}
		}
	}
}
