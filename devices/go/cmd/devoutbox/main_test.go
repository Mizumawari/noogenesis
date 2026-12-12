package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"path/filepath"
	"testing"
	"time"

	"github.com/Mizumawari/noogenesis/devices/go/persist"
)

func TestPendingAckCompact(t *testing.T) {
	p := filepath.Join(t.TempDir(), "o.jsonl")
	ob := persist.Outbox{Path: p, AcksPath: p + ".acks"}
	k1, k2 := persist.KeyFor("s", "1"), persist.KeyFor("s", "2")
	if _, err := ob.Append([]persist.Entry{
		{Key: k1, At: 0, TTL: 10, Event: json.RawMessage(`{}`)},
		{Key: k2, At: 100, TTL: 10, Event: json.RawMessage(`{}`)},
	}, 0); err != nil {
		t.Fatal(err)
	}
	var out bytes.Buffer
	if err := run([]string{"-outbox", p, "pending", "-now", "105"}, &out); err != nil {
		t.Fatal(err)
	}
	var v struct{ Pending, Expired []persist.Entry }
	json.Unmarshal(out.Bytes(), &v)
	if len(v.Pending) != 1 || v.Pending[0].Key != k2 || len(v.Expired) != 1 {
		t.Fatalf("%s", out.String())
	}
	if err := run([]string{"-outbox", p, "ack", k2}, &out); err != nil {
		t.Fatal(err)
	}
	out.Reset()
	run([]string{"-outbox", p, "pending", "-now", "105"}, &out)
	json.Unmarshal(out.Bytes(), &v)
	if len(v.Pending) != 0 {
		t.Fatalf("ack ignored: %s", out.String())
	}
	out.Reset()
	if err := run([]string{"-outbox", p, "compact", "-now", "10000", "-horizon", "100"}, &out); err != nil {
		t.Fatal(err)
	}
	var cr persist.CompactResult
	json.Unmarshal(out.Bytes(), &cr)
	// Both entries are handled and past the horizon; the highest-seq one is
	// kept so that seq never goes backward on the next append.
	if cr.Dropped != 1 || cr.KeptForSeq != 1 {
		t.Fatalf("compact: %s", out.String())
	}
	if err := run([]string{"-outbox", p, "nope"}, &out); err == nil {
		t.Fatal("unknown command accepted")
	}
}

// A producer (devrun) takes the outbox lock only around each append. A
// consumer's ack must succeed between appends, wait out a brief overlap,
// and fail (not hang) if the lock is held past -lock-wait.
func TestAckBetweenProducerAppends(t *testing.T) {
	p := filepath.Join(t.TempDir(), "o.jsonl")
	ob := persist.Outbox{Path: p, AcksPath: p + ".acks"}
	produce := func(id string) {
		unlock, err := persist.LockWait(p+".lock", time.Second)
		if err != nil {
			t.Fatal(err)
		}
		defer unlock()
		if _, err := ob.Append([]persist.Entry{{Key: persist.KeyFor("s", id), At: 0,
			Event: json.RawMessage(`{}`)}}, 0); err != nil {
			t.Fatal(err)
		}
	}
	produce("1")
	var out bytes.Buffer
	if err := run([]string{"-outbox", p, "ack", persist.KeyFor("s", "1")}, &out); err != nil {
		t.Fatalf("ack between appends: %v", err)
	}
	produce("2")

	// Brief overlap: producer holds the lock for 100 ms; ack waits.
	hold, err := persist.Lock(p + ".lock")
	if err != nil {
		t.Fatal(err)
	}
	go func(release func() error) { time.Sleep(100 * time.Millisecond); release() }(hold)
	if err := run([]string{"-outbox", p, "-lock-wait", "5s", "ack", persist.KeyFor("s", "2")}, &out); err != nil {
		t.Fatalf("ack during brief overlap: %v", err)
	}
	if err := run([]string{"-outbox", p, "compact", "-now", "1", "-horizon", "100"}, &out); err != nil {
		t.Fatalf("compact between appends: %v", err)
	}
	produce("3")
	live, _, err := ob.Pending(1)
	if err != nil || len(live) != 1 || live[0].Key != persist.KeyFor("s", "3") {
		t.Fatalf("pending after acks: %v %v", live, err)
	}

	// Held past -lock-wait: ack fails with ErrLocked.
	hold, err = persist.Lock(p + ".lock")
	if err != nil {
		t.Fatal(err)
	}
	defer hold()
	err = run([]string{"-outbox", p, "-lock-wait", "50ms", "ack", persist.KeyFor("s", "3")}, &out)
	if !errors.Is(err, persist.ErrLocked) {
		t.Fatalf("expected ErrLocked, got %v", err)
	}
}
