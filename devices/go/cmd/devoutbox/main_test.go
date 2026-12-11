package main

import (
	"bytes"
	"encoding/json"
	"path/filepath"
	"testing"

	"github.com/Mizumawari/noogenesis/devices/go/persist"
)

func TestPendingAndAck(t *testing.T) {
	p := filepath.Join(t.TempDir(), "o.jsonl")
	ob := persist.Outbox{Path: p, AcksPath: p + ".acks"}
	if _, err := ob.Append([]persist.Entry{
		{Key: "s/1", At: 0, TTL: 10, Event: json.RawMessage(`{}`)},
		{Key: "s/2", At: 100, TTL: 10, Event: json.RawMessage(`{}`)},
	}); err != nil {
		t.Fatal(err)
	}
	var out bytes.Buffer
	if err := run([]string{"-outbox", p, "pending", "-now", "105"}, &out); err != nil {
		t.Fatal(err)
	}
	var v struct{ Pending, Expired []persist.Entry }
	json.Unmarshal(out.Bytes(), &v)
	if len(v.Pending) != 1 || v.Pending[0].Key != "s/2" || len(v.Expired) != 1 {
		t.Fatalf("%s", out.String())
	}
	if err := run([]string{"-outbox", p, "ack", "s/2"}, &out); err != nil {
		t.Fatal(err)
	}
	out.Reset()
	run([]string{"-outbox", p, "pending", "-now", "105"}, &out)
	json.Unmarshal(out.Bytes(), &v)
	if len(v.Pending) != 0 {
		t.Fatalf("ack ignored: %s", out.String())
	}
	if err := run([]string{"-outbox", p, "nope"}, &out); err == nil {
		t.Fatal("unknown command accepted")
	}
}
