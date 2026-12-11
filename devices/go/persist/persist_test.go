package persist

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func man(gen int64, ids ...string) Manifest {
	m := Manifest{Generation: gen, Previous: gen - 1, Cursor: Cursor{Events: gen * 10, LastID: "e"}}
	for _, id := range ids {
		m.Devices = append(m.Devices, DeviceRecord{ID: id, Kind: "k", Version: "1", State: "enabled"})
	}
	return m
}

func TestCommitLoadRoundTripAndPrune(t *testing.T) {
	dir := t.TempDir()
	if _, err := Load(dir); err != ErrNoState {
		t.Fatalf("empty dir: %v", err)
	}
	for g := int64(1); g <= 5; g++ {
		if err := Commit(dir, man(g, "a", "b"), map[string][]byte{"a": []byte(`{"g":` + string(rune('0'+g)) + `}`)}, 3); err != nil {
			t.Fatal(err)
		}
	}
	l, err := Load(dir)
	if err != nil {
		t.Fatal(err)
	}
	if l.Manifest.Generation != 5 || l.Manifest.Cursor.Events != 50 || string(l.States["a"]) != `{"g":5}` || l.FellBack {
		t.Fatalf("loaded %+v", l)
	}
	if _, ok := l.States["b"]; ok {
		t.Fatal("device without state got a file")
	}
	if got := generations(dir); len(got) != 3 || got[0] != 5 {
		t.Fatalf("prune kept %v", got)
	}
	fi, _ := os.Stat(filepath.Join(dir, genName(5), "a.state"))
	if fi.Mode().Perm() != 0o600 {
		t.Fatalf("state file mode %v", fi.Mode().Perm())
	}
}

func TestUnflippedGenerationIsIgnored(t *testing.T) {
	dir := t.TempDir()
	if err := Commit(dir, man(1, "a"), map[string][]byte{"a": []byte("one")}, 3); err != nil {
		t.Fatal(err)
	}
	m := man(2, "a") // crash after writing the generation, before CURRENT moved
	if err := writeGeneration(dir, &m, map[string][]byte{"a": []byte("two")}); err != nil {
		t.Fatal(err)
	}
	l, err := Load(dir)
	if err != nil || l.Manifest.Generation != 1 || string(l.States["a"]) != "one" {
		t.Fatalf("got %+v %v", l, err)
	}
}

func TestCorruptNewestFallsBackOrFailsClosed(t *testing.T) {
	dir := t.TempDir()
	for g := int64(1); g <= 2; g++ {
		if err := Commit(dir, man(g, "a"), map[string][]byte{"a": []byte("v")}, 3); err != nil {
			t.Fatal(err)
		}
	}
	if err := os.WriteFile(filepath.Join(dir, genName(2), "a.state"), []byte("tampered"), 0o600); err != nil {
		t.Fatal(err)
	}
	l, err := Load(dir)
	if err != nil || l.Manifest.Generation != 1 || !l.FellBack || !strings.Contains(strings.Join(l.Problems, " "), "checksum") {
		t.Fatalf("fallback: %+v %v", l, err)
	}
	if err := os.WriteFile(filepath.Join(dir, genName(1), "manifest.json"), []byte("{"), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := Load(dir); err == nil || !strings.Contains(err.Error(), "failing closed") {
		t.Fatalf("all corrupt should fail closed: %v", err)
	}
}

func TestPointerAndIDSafety(t *testing.T) {
	dir := t.TempDir()
	if err := Commit(dir, man(1, "../x"), map[string][]byte{"../x": []byte("v")}, 3); err == nil {
		t.Fatal("unsafe id accepted")
	}
	if err := Commit(dir, man(1, "a"), map[string][]byte{"a": []byte("v")}, 3); err != nil {
		t.Fatal(err)
	}
	if err := Commit(dir, man(1, "a"), nil, 3); err == nil {
		t.Fatal("generation overwrite accepted")
	}
	os.Remove(filepath.Join(dir, current))
	os.Symlink("/etc/passwd", filepath.Join(dir, current))
	if _, err := Load(dir); err != nil && !strings.Contains(err.Error(), "symlink") {
		t.Fatalf("unexpected: %v", err)
	}
	l, err := Load(dir) // symlinked CURRENT is distrusted; generations still verify
	if err != nil || !l.FellBack {
		t.Fatalf("symlinked CURRENT: %+v %v", l, err)
	}
}

func TestOutboxDedupAckExpiry(t *testing.T) {
	dir := t.TempDir()
	ob := Outbox{Path: filepath.Join(dir, "o.jsonl"), AcksPath: filepath.Join(dir, "o.acks")}
	ev := json.RawMessage(`{"id":"x"}`)
	seq, err := ob.Append([]Entry{{Key: "s/1", At: 0, TTL: 100, Event: ev}, {Key: "s/2", At: 50, TTL: 0, Event: ev}})
	if err != nil || seq != 2 {
		t.Fatal(seq, err)
	}
	if seq, _ = ob.Append([]Entry{{Key: "s/1", At: 0, Event: ev}, {Key: "s/3", At: 60, TTL: 10, Event: ev}}); seq != 3 {
		t.Fatalf("dedup failed: seq %d", seq)
	}
	f, _ := os.OpenFile(ob.Path, os.O_APPEND|os.O_WRONLY, 0)
	f.WriteString(`{"seq": 9, "key": "torn`) // crash mid-write
	f.Close()
	live, expired, err := ob.Pending(80)
	if err != nil || len(live) != 2 || len(expired) != 1 || expired[0].Key != "s/3" {
		t.Fatalf("pending: %v %v %v", live, expired, err)
	}
	if err := ob.Ack([]string{"s/1"}); err != nil {
		t.Fatal(err)
	}
	live, _, _ = ob.Pending(80)
	if len(live) != 1 || live[0].Key != "s/2" {
		t.Fatalf("after ack: %v", live)
	}
}
