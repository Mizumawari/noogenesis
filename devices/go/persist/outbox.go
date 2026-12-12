package persist

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"sort"
)

// Outbox is a durable, append-only list of escalations waiting for a
// consumer (a local model, an agent session, a person). It decouples the
// always-on devices from consumers that may be unavailable: escalations
// accumulate while the consumer is down and are offered again on its next
// invocation.
//
// Delivery is not validation: an ack means "handled by the consumer", not
// "verified". Entries are keyed by an unambiguous (source, id) tuple. A
// repeated key with an identical payload is a duplicate (replay after a
// crash) and is skipped; a repeated key with a different payload is a
// conflict: it is not appended, and is written to <path>.conflicts.
//
// Writers must hold Lock(<path>.lock). An incomplete final line left by a
// crash is quarantined before the next write; any other malformed line is
// an error, never silently skipped.
type Outbox struct {
	Path     string
	AcksPath string
	// Limit caps unacknowledged, unexpired entries; further entries are
	// rejected and counted (0 = no limit).
	Limit int
}

// Entry is one outbox line.
type Entry struct {
	Seq   int64           `json:"seq"`
	Key   string          `json:"key"` // KeyFor(source, id)
	At    float64         `json:"at"`  // event time
	TTL   float64         `json:"ttl"` // seconds; 0 = no expiry
	Event json.RawMessage `json:"event"`
}

// AppendResult reports what Append did.
type AppendResult struct {
	Seq        int64 `json:"seq"`
	Added      int   `json:"added"`
	Duplicates int   `json:"duplicates"`
	Conflicts  int   `json:"conflicts"`
	Rejected   int   `json:"rejected"`
}

// KeyFor encodes (source, id) unambiguously, whatever characters they hold.
func KeyFor(source, id string) string {
	b, _ := json.Marshal([2]string{source, id})
	return string(b)
}

func (e Entry) validate() error {
	if e.Key == "" {
		return errors.New("empty key")
	}
	var obj map[string]any
	if err := json.Unmarshal(e.Event, &obj); err != nil {
		return fmt.Errorf("event is not a JSON object: %w", err)
	}
	return nil
}

func readJSONL[T any](path string) ([]T, bool, error) {
	var out []T
	torn, err := readLines(path, func(_ int, b []byte) error {
		var v T
		if err := json.Unmarshal(b, &v); err != nil {
			return err
		}
		out = append(out, v)
		return nil
	})
	if errors.Is(err, os.ErrNotExist) {
		return nil, false, nil
	}
	return out, torn, err
}

// Entries returns every complete entry in order, or an error if any
// complete line is malformed.
func (o Outbox) Entries() ([]Entry, error) {
	es, _, err := readJSONL[Entry](o.Path)
	if err != nil {
		return nil, err
	}
	for _, e := range es {
		if err := e.validate(); err != nil {
			return nil, fmt.Errorf("%s: seq %d: %w", filepath.Base(o.Path), e.Seq, err)
		}
	}
	return es, nil
}

type ack struct {
	Key string `json:"key"`
}

func (o Outbox) acked() (map[string]bool, error) {
	as, _, err := readJSONL[ack](o.AcksPath)
	if err != nil {
		return nil, err
	}
	m := map[string]bool{}
	for _, a := range as {
		m[a.Key] = true
	}
	return m, nil
}

func appendLines(path string, lines [][]byte) error {
	_, statErr := os.Stat(path)
	if err := repairTail(path); err != nil {
		return err
	}
	f, err := os.OpenFile(path, os.O_WRONLY|os.O_APPEND|os.O_CREATE, 0o600)
	if err != nil {
		return err
	}
	var buf bytes.Buffer
	for _, l := range lines {
		buf.Write(l)
		buf.WriteByte('\n')
	}
	if _, err := f.Write(buf.Bytes()); err != nil {
		f.Close()
		return err
	}
	if err := f.Sync(); err != nil {
		f.Close()
		return err
	}
	if err := f.Close(); err != nil {
		return err
	}
	if errors.Is(statErr, os.ErrNotExist) {
		return syncDir(filepath.Dir(path))
	}
	return nil
}

// Append adds new entries at time now (used for the Limit check).
func (o Outbox) Append(entries []Entry, now float64) (AppendResult, error) {
	var res AppendResult
	existing, err := o.Entries()
	if err != nil {
		return res, err
	}
	byKey := map[string]json.RawMessage{}
	for _, e := range existing {
		byKey[e.Key] = e.Event
		if e.Seq > res.Seq {
			res.Seq = e.Seq
		}
	}
	live := 0
	if o.Limit > 0 {
		l, _, err := o.Pending(now)
		if err != nil {
			return res, err
		}
		live = len(l)
	}
	var lines, conflicts [][]byte
	for _, e := range entries {
		if err := e.validate(); err != nil {
			return res, err
		}
		if prev, ok := byKey[e.Key]; ok {
			if bytes.Equal(compact(prev), compact(e.Event)) {
				res.Duplicates++
			} else {
				res.Conflicts++
				b, err := json.Marshal(e)
				if err != nil {
					return res, err
				}
				conflicts = append(conflicts, b)
			}
			continue
		}
		if o.Limit > 0 && live >= o.Limit {
			res.Rejected++
			continue
		}
		res.Seq++
		e.Seq = res.Seq
		b, err := json.Marshal(e)
		if err != nil {
			return res, err
		}
		lines = append(lines, b)
		byKey[e.Key] = e.Event
		res.Added++
		live++
	}
	if len(conflicts) > 0 {
		if err := appendLines(o.Path+".conflicts", conflicts); err != nil {
			return res, err
		}
	}
	if len(lines) > 0 {
		if err := appendLines(o.Path, lines); err != nil {
			return res, err
		}
	}
	return res, nil
}

func compact(b []byte) []byte {
	var buf bytes.Buffer
	if err := json.Compact(&buf, b); err != nil {
		return b
	}
	return buf.Bytes()
}

// Ack records that the consumer has handled these keys (delivery, not
// validation).
func (o Outbox) Ack(keys []string) error {
	var lines [][]byte
	for _, k := range keys {
		if k == "" {
			return errors.New("empty key")
		}
		b, err := json.Marshal(ack{k})
		if err != nil {
			return err
		}
		lines = append(lines, b)
	}
	return appendLines(o.AcksPath, lines)
}

// Pending returns unacknowledged entries split into live and expired at
// time now. Expired entries must not be acted on as if current.
func (o Outbox) Pending(now float64) (live, expired []Entry, err error) {
	acked, err := o.acked()
	if err != nil {
		return nil, nil, err
	}
	all, err := o.Entries()
	if err != nil {
		return nil, nil, err
	}
	for _, e := range all {
		if acked[e.Key] {
			continue
		}
		if e.TTL > 0 && now > e.At+e.TTL {
			expired = append(expired, e)
		} else {
			live = append(live, e)
		}
	}
	sort.Slice(live, func(i, j int) bool { return live[i].Seq < live[j].Seq })
	return live, expired, nil
}

// CompactResult reports what Compact removed.
type CompactResult struct {
	Kept    int `json:"kept"`
	Dropped int `json:"dropped"`
	// KeptForSeq is 1 when the highest-seq entry was droppable but kept
	// (counted in Kept) so that seq never goes backward.
	KeptForSeq int `json:"kept_for_seq,omitempty"`
}

// Compact bounds disk and memory: it rewrites the outbox keeping every
// unacknowledged, unexpired entry and, for the idempotency horizon, the
// acknowledged or expired entries newer than now-horizon (so that a replay
// within the horizon is still recognised as a duplicate). Older handled
// entries are dropped; a replay older than the horizon could re-add them,
// so the horizon must exceed the oldest input a host may replay.
//
// The entry with the highest seq is always kept, even when it is
// droppable. Append derives the next seq from the highest seq in the file,
// so dropping the newest entries would let later appends reuse lower seq
// values. Keeping that one entry makes seq monotonic across compaction,
// whether or not a producer is running (compaction and append are both
// serialised by <path>.lock).
func (o Outbox) Compact(now, horizon float64) (CompactResult, error) {
	var res CompactResult
	acked, err := o.acked()
	if err != nil {
		return res, err
	}
	all, err := o.Entries()
	if err != nil {
		return res, err
	}
	top := -1
	for i, e := range all {
		if top < 0 || e.Seq > all[top].Seq {
			top = i
		}
	}
	var keep []Entry
	keepKeys := map[string]bool{}
	for i, e := range all {
		handled := acked[e.Key] || (e.TTL > 0 && now > e.At+e.TTL)
		if handled && e.At < now-horizon {
			if i != top {
				res.Dropped++
				continue
			}
			res.KeptForSeq = 1
		}
		keep = append(keep, e)
		keepKeys[e.Key] = true
	}
	res.Kept = len(keep)
	if err := rewrite(o.Path, keep, func(e Entry) any { return e }); err != nil {
		return res, err
	}
	var acks []ack
	for k := range acked {
		if keepKeys[k] {
			acks = append(acks, ack{k})
		}
	}
	sort.Slice(acks, func(i, j int) bool { return acks[i].Key < acks[j].Key })
	return res, rewrite(o.AcksPath, acks, func(a ack) any { return a })
}

func rewrite[T any](path string, items []T, enc func(T) any) error {
	dir := filepath.Dir(path)
	f, err := os.CreateTemp(dir, "."+filepath.Base(path)+".*.tmp")
	if err != nil {
		return err
	}
	tmp := f.Name()
	defer os.Remove(tmp)
	var buf bytes.Buffer
	for _, it := range items {
		b, err := json.Marshal(enc(it))
		if err != nil {
			f.Close()
			return err
		}
		buf.Write(b)
		buf.WriteByte('\n')
	}
	if _, err := f.Write(buf.Bytes()); err != nil {
		f.Close()
		return err
	}
	if err := f.Sync(); err != nil {
		f.Close()
		return err
	}
	if err := f.Close(); err != nil {
		return err
	}
	if err := os.Rename(tmp, path); err != nil {
		return err
	}
	return syncDir(dir)
}
