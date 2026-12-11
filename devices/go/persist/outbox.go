package persist

import (
	"bufio"
	"encoding/json"
	"errors"
	"os"
	"sort"
)

// Outbox is a durable, append-only list of escalations waiting for a
// consumer (a local model, an agent session, a human). It decouples the
// always-on devices from consumers that may be unavailable: escalations
// accumulate while the consumer is down and are offered again on its next
// invocation. Entries are de-duplicated by (source, id), so replay after a
// crash does not create duplicates. Acknowledgements live in a separate
// append-only file.
type Outbox struct {
	Path     string
	AcksPath string
}

// Entry is one outbox line. Event is the escalation as emitted.
type Entry struct {
	Seq   int64           `json:"seq"`
	Key   string          `json:"key"` // source + "/" + id
	At    float64         `json:"at"`  // event time
	TTL   float64         `json:"ttl"` // seconds; 0 = no expiry
	Event json.RawMessage `json:"event"`
}

func (o Outbox) read(path string, each func([]byte) error) error {
	f, err := os.Open(path)
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	if err != nil {
		return err
	}
	defer f.Close()
	sc := bufio.NewScanner(f)
	sc.Buffer(make([]byte, 1<<20), 1<<24)
	for sc.Scan() {
		if len(sc.Bytes()) == 0 {
			continue
		}
		if err := each(sc.Bytes()); err != nil {
			// a torn final line after a crash is ignored, not fatal
			continue
		}
	}
	return sc.Err()
}

// Entries returns every outbox entry in order.
func (o Outbox) Entries() ([]Entry, error) {
	var out []Entry
	err := o.read(o.Path, func(b []byte) error {
		var e Entry
		if err := json.Unmarshal(b, &e); err != nil {
			return err
		}
		out = append(out, e)
		return nil
	})
	return out, err
}

// Append adds entries whose key is not yet present, fsyncs, and returns
// the last sequence number.
func (o Outbox) Append(entries []Entry) (int64, error) {
	existing, err := o.Entries()
	if err != nil {
		return 0, err
	}
	seen := map[string]bool{}
	var seq int64
	for _, e := range existing {
		seen[e.Key] = true
		if e.Seq > seq {
			seq = e.Seq
		}
	}
	f, err := os.OpenFile(o.Path, os.O_WRONLY|os.O_APPEND|os.O_CREATE, 0o600)
	if err != nil {
		return 0, err
	}
	w := bufio.NewWriter(f)
	for _, e := range entries {
		if seen[e.Key] {
			continue
		}
		seen[e.Key] = true
		seq++
		e.Seq = seq
		b, _ := json.Marshal(e)
		w.Write(append(b, '\n'))
	}
	if err := w.Flush(); err != nil {
		f.Close()
		return 0, err
	}
	if err := f.Sync(); err != nil {
		f.Close()
		return 0, err
	}
	return seq, f.Close()
}

// Ack records that the consumer has handled these keys.
func (o Outbox) Ack(keys []string) error {
	f, err := os.OpenFile(o.AcksPath, os.O_WRONLY|os.O_APPEND|os.O_CREATE, 0o600)
	if err != nil {
		return err
	}
	w := bufio.NewWriter(f)
	for _, k := range keys {
		b, _ := json.Marshal(map[string]string{"key": k})
		w.Write(append(b, '\n'))
	}
	if err := w.Flush(); err != nil {
		f.Close()
		return err
	}
	if err := f.Sync(); err != nil {
		f.Close()
		return err
	}
	return f.Close()
}

// Pending returns unacknowledged entries split into live and expired at
// time now (event clock or Unix time, consistent with the entries).
// Expired entries must not be acted on as if current.
func (o Outbox) Pending(now float64) (live, expired []Entry, err error) {
	acked := map[string]bool{}
	if err := o.read(o.AcksPath, func(b []byte) error {
		var a struct {
			Key string `json:"key"`
		}
		if err := json.Unmarshal(b, &a); err != nil {
			return err
		}
		acked[a.Key] = true
		return nil
	}); err != nil {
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
