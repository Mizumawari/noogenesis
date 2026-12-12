package persist

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func man(gen int64, ids ...string) Manifest {
	m := Manifest{Generation: gen, Previous: gen - 1, Cursor: Cursor{Events: gen * 10, LastID: "e"}}
	for _, id := range ids {
		m.Devices = append(m.Devices, DeviceRecord{ID: id, Kind: "k", Version: "1", State: "enabled"})
	}
	return m
}

func commitN(t *testing.T, dir string, from, to int64) {
	t.Helper()
	for g := from; g <= to; g++ {
		if err := Commit(dir, man(g, "a", "b"), map[string][]byte{"a": []byte(fmt.Sprintf(`{"g":%d}`, g))}, 3); err != nil {
			t.Fatal(err)
		}
	}
}

func TestCommitLoadRoundTripAndPrune(t *testing.T) {
	dir := t.TempDir()
	if _, err := Load(dir); err != ErrNoState {
		t.Fatalf("empty dir: %v", err)
	}
	commitN(t, dir, 1, 5)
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
	if got := dirGenerations(dir); len(got) != 3 || got[0] != 5 {
		t.Fatalf("prune kept %v", got)
	}
	fi, _ := os.Stat(filepath.Join(dir, genName(5), "a.state"))
	if fi.Mode().Perm() != 0o600 {
		t.Fatalf("state file mode %v", fi.Mode().Perm())
	}
}

// An uncommitted generation between committed ones is never selected,
// even when falling back past a damaged newest generation.
func TestUncommittedGenerationNeverSelected(t *testing.T) {
	dir := t.TempDir()
	commitN(t, dir, 1, 1)
	m := man(2, "a") // written, never committed (crash before the log append)
	if _, err := WriteGeneration(dir, &m, map[string][]byte{"a": []byte("uncommitted")}); err != nil {
		t.Fatal(err)
	}
	if err := Commit(dir, man(3, "a"), map[string][]byte{"a": []byte("three")}, 5); err != nil {
		t.Fatal(err)
	}
	if l, err := Load(dir); err != nil || l.Manifest.Generation != 3 {
		t.Fatalf("got %+v %v", l, err)
	}
	os.WriteFile(filepath.Join(dir, genName(3), "a.state"), []byte("tampered"), 0o600)
	l, err := Load(dir)
	if err != nil || l.Manifest.Generation != 1 || !l.FellBack {
		t.Fatalf("fallback must skip uncommitted gen 2: %+v %v", l, err)
	}
	if NextGeneration(dir) != 4 {
		t.Fatalf("next generation %d", NextGeneration(dir))
	}
}

func TestCommitLogIsAuthority(t *testing.T) {
	dir := t.TempDir()
	commitN(t, dir, 1, 2)
	// torn final record: not committed, reported
	f, _ := os.OpenFile(filepath.Join(dir, commitLog), os.O_APPEND|os.O_WRONLY, 0)
	f.WriteString(`{"generation": 3, "manifest_sha`)
	f.Close()
	l, err := Load(dir)
	if err != nil || l.Manifest.Generation != 2 || !strings.Contains(strings.Join(l.Problems, " "), "incomplete") {
		t.Fatalf("torn log: %+v %v", l, err)
	}
	// next commit repairs the tail and continues
	if err := Commit(dir, man(NextGeneration(dir), "a"), nil, 3); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(filepath.Join(dir, commitLog+".quarantine")); err != nil {
		t.Fatal("torn record not quarantined")
	}
	if l, err := Load(dir); err != nil || l.Manifest.Generation != 3 {
		t.Fatalf("after repair: %+v %v", l, err)
	}
	// interior corruption: fail closed
	b, _ := os.ReadFile(filepath.Join(dir, commitLog))
	os.WriteFile(filepath.Join(dir, commitLog), append([]byte("garbage\n"), b...), 0o600)
	if _, err := Load(dir); err == nil || !strings.Contains(err.Error(), "failing closed") {
		t.Fatalf("corrupt log: %v", err)
	}
	// missing log with generations present: fail closed, not "new"
	os.Remove(filepath.Join(dir, commitLog))
	if _, err := Load(dir); err == nil || errors.Is(err, ErrNoState) {
		t.Fatalf("missing log treated as new: %v", err)
	}
}

func TestManifestMustMatchCommitRecord(t *testing.T) {
	dir := t.TempDir()
	commitN(t, dir, 1, 2)
	p := filepath.Join(dir, genName(2), "manifest.json")
	b, _ := os.ReadFile(p)
	os.WriteFile(p, []byte(strings.Replace(string(b), `"restarts": 0`, `"restarts": 9`, 1)), 0o600)
	l, err := Load(dir)
	if err != nil || l.Manifest.Generation != 1 || !strings.Contains(strings.Join(l.Problems, " "), "manifest checksum") {
		t.Fatalf("edited manifest accepted: %+v %v", l, err)
	}
	os.RemoveAll(filepath.Join(dir, genName(1)))
	if _, err := Load(dir); err == nil || !strings.Contains(err.Error(), "failing closed") {
		t.Fatalf("nothing valid should fail closed: %v", err)
	}
}

func TestIDSafetyAndNoOverwrite(t *testing.T) {
	dir := t.TempDir()
	if err := Commit(dir, man(1, "../x"), map[string][]byte{"../x": []byte("v")}, 3); err == nil {
		t.Fatal("unsafe id accepted")
	}
	commitN(t, dir, 1, 1)
	if err := Commit(dir, man(1, "a"), nil, 3); err == nil {
		t.Fatal("generation overwrite accepted")
	}
}

func TestLockIsExclusive(t *testing.T) {
	p := filepath.Join(t.TempDir(), "LOCK")
	release, err := Lock(p)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := Lock(p); !errors.Is(err, ErrLocked) {
		t.Fatalf("second lock: %v", err)
	}
	release()
	r2, err := Lock(p)
	if err != nil {
		t.Fatal(err)
	}
	r2()
}

func ob(t *testing.T) Outbox {
	dir := t.TempDir()
	return Outbox{Path: filepath.Join(dir, "o.jsonl"), AcksPath: filepath.Join(dir, "o.acks")}
}

func ent(src, id string, at, ttl float64, payload string) Entry {
	return Entry{Key: KeyFor(src, id), At: at, TTL: ttl, Event: json.RawMessage(payload)}
}

func TestOutboxKeysDuplicatesConflicts(t *testing.T) {
	o := ob(t)
	if KeyFor("a/b", "c") == KeyFor("a", "b/c") {
		t.Fatal("ambiguous key encoding")
	}
	res, err := o.Append([]Entry{ent("s", "1", 0, 100, `{"v":1}`), ent("s", "2", 50, 0, `{"v":2}`)}, 0)
	if err != nil || res.Added != 2 || res.Seq != 2 {
		t.Fatal(res, err)
	}
	res, err = o.Append([]Entry{ent("s", "1", 0, 100, `{ "v" : 1 }`), ent("s", "2", 50, 0, `{"v":99}`),
		ent("s", "3", 60, 10, `{"v":3}`)}, 0)
	if err != nil || res.Duplicates != 1 || res.Conflicts != 1 || res.Added != 1 || res.Seq != 3 {
		t.Fatalf("%+v %v", res, err)
	}
	if b, _ := os.ReadFile(o.Path + ".conflicts"); !strings.Contains(string(b), `"v":99`) {
		t.Fatal("conflict not recorded")
	}
	if _, err := o.Append([]Entry{{Key: "", Event: json.RawMessage(`{}`)}}, 0); err == nil {
		t.Fatal("empty key accepted")
	}
	if _, err := o.Append([]Entry{{Key: "k", Event: json.RawMessage(`[1]`)}}, 0); err == nil {
		t.Fatal("non-object event accepted")
	}
}

func TestOutboxTornTailRepairAndInteriorCorruption(t *testing.T) {
	o := ob(t)
	o.Append([]Entry{ent("s", "1", 0, 0, `{}`)}, 0)
	f, _ := os.OpenFile(o.Path, os.O_APPEND|os.O_WRONLY, 0)
	f.WriteString(`{"seq": 2, "key": "torn`) // crash mid-write, no newline
	f.Close()
	if es, err := o.Entries(); err != nil || len(es) != 1 {
		t.Fatalf("torn tail should be ignored on read: %v %v", es, err)
	}
	if _, err := o.Append([]Entry{ent("s", "2", 1, 0, `{}`)}, 0); err != nil {
		t.Fatal(err)
	}
	es, err := o.Entries()
	if err != nil || len(es) != 2 || es[1].Key != KeyFor("s", "2") {
		t.Fatalf("entry lost after torn tail: %v %v", es, err)
	}
	if b, _ := os.ReadFile(o.Path + ".quarantine"); !strings.Contains(string(b), "torn") {
		t.Fatal("torn bytes not quarantined")
	}
	b, _ := os.ReadFile(o.Path)
	os.WriteFile(o.Path, append([]byte("not json\n"), b...), 0o600)
	if _, err := o.Entries(); err == nil || !strings.Contains(err.Error(), "line 1") {
		t.Fatalf("interior corruption silently skipped: %v", err)
	}
	if _, _, err := o.Pending(0); err == nil {
		t.Fatal("Pending ignored corruption")
	}
}

func TestOutboxAckExpiryLimitAndCompaction(t *testing.T) {
	o := ob(t)
	o.Limit = 2
	res, _ := o.Append([]Entry{ent("s", "1", 0, 10, `{}`), ent("s", "2", 100, 0, `{}`), ent("s", "3", 100, 0, `{}`)}, 5)
	if res.Added != 2 || res.Rejected != 1 {
		t.Fatalf("limit: %+v", res)
	}
	live, expired, _ := o.Pending(50)
	if len(live) != 1 || len(expired) != 1 {
		t.Fatalf("pending at 50: %v %v", live, expired)
	}
	if err := o.Ack([]string{KeyFor("s", "2")}); err != nil {
		t.Fatal(err)
	}
	live, _, _ = o.Pending(50)
	if len(live) != 0 {
		t.Fatalf("ack ignored: %v", live)
	}
	// compaction: expired s/1 (at 0) is older than the horizon; acked s/2 (at 100) is not
	cr, err := o.Compact(1000, 950)
	if err != nil || cr.Dropped != 1 || cr.Kept != 1 {
		t.Fatalf("compact: %+v %v", cr, err)
	}
	res, _ = o.Append([]Entry{ent("s", "2", 100, 0, `{}`)}, 1000)
	if res.Duplicates != 1 {
		t.Fatalf("replay within the horizon must stay a duplicate: %+v", res)
	}
}

func TestCrashDuringFirstCommitHoldsNoState(t *testing.T) {
	dir := t.TempDir()
	if err := Init(dir); err != nil {
		t.Fatal(err)
	}
	m := man(1, "a")
	if _, err := WriteGeneration(dir, &m, map[string][]byte{"a": []byte("x")}); err != nil {
		t.Fatal(err)
	}
	if _, err := Load(dir); err != ErrNoState {
		t.Fatalf("uncommitted first generation: %v", err)
	}
	if NextGeneration(dir) != 2 {
		t.Fatal("uncommitted generation number reused")
	}
}

func TestLockWaitRetriesUntilReleaseAndTimesOut(t *testing.T) {
	p := filepath.Join(t.TempDir(), "o.lock")
	release, err := Lock(p)
	if err != nil {
		t.Fatal(err)
	}
	// Held past the timeout: ErrLocked after waiting.
	start := time.Now()
	if _, err := LockWait(p, 100*time.Millisecond); !errors.Is(err, ErrLocked) {
		t.Fatalf("expected ErrLocked after timeout, got %v", err)
	}
	if d := time.Since(start); d < 100*time.Millisecond {
		t.Fatalf("returned before timeout: %v", d)
	}
	// Released within the timeout: succeeds.
	go func() { time.Sleep(50 * time.Millisecond); release() }()
	r2, err := LockWait(p, 5*time.Second)
	if err != nil {
		t.Fatalf("LockWait after release: %v", err)
	}
	if _, err := Lock(p); !errors.Is(err, ErrLocked) {
		t.Fatalf("LockWait did not hold the lock: %v", err)
	}
	r2()
}

// LockWait must not start an attempt after its deadline: a lock released
// during the final sleep is not acquired by a caller that already timed out.
func TestLockWaitNoAttemptAfterDeadline(t *testing.T) {
	p := filepath.Join(t.TempDir(), "o.lock")
	release, err := Lock(p)
	if err != nil {
		t.Fatal(err)
	}
	old := LockWaitPoll
	LockWaitPoll = 200 * time.Millisecond
	defer func() { LockWaitPoll = old }()
	go func() { time.Sleep(80 * time.Millisecond); release() }()
	if r, err := LockWait(p, 50*time.Millisecond); !errors.Is(err, ErrLocked) {
		if r != nil {
			r()
		}
		t.Fatalf("acquired after deadline: %v", err)
	}
}

// Compaction that would drop the newest entries keeps the highest-seq one,
// so the next append never reuses a seq (with or without a live producer).
func TestCompactKeepsSeqMonotonic(t *testing.T) {
	o := ob(t)
	if _, err := o.Append([]Entry{ent("s", "1", 0, 0, `{}`), ent("s", "2", 0, 0, `{}`)}, 0); err != nil {
		t.Fatal(err)
	}
	if err := o.Ack([]string{KeyFor("s", "1"), KeyFor("s", "2")}); err != nil {
		t.Fatal(err)
	}
	cr, err := o.Compact(1000, 10) // both handled and older than the horizon
	if err != nil || cr.Dropped != 1 || cr.Kept != 1 || cr.KeptForSeq != 1 {
		t.Fatalf("compact: %+v %v", cr, err)
	}
	live, expired, _ := o.Pending(1000)
	if len(live) != 0 || len(expired) != 0 {
		t.Fatalf("kept seq anchor must stay handled: %v %v", live, expired)
	}
	res, err := o.Append([]Entry{ent("s", "3", 1000, 0, `{}`)}, 1000)
	if err != nil || res.Seq != 3 {
		t.Fatalf("seq after compaction = %d (want 3): %v", res.Seq, err)
	}
	// A second compaction moves the anchor to the new top entry.
	if err := o.Ack([]string{KeyFor("s", "3")}); err != nil {
		t.Fatal(err)
	}
	cr, err = o.Compact(5000, 10)
	if err != nil || cr.Kept != 1 || cr.Dropped != 1 {
		t.Fatalf("second compact: %+v %v", cr, err)
	}
	es, _ := o.Entries()
	if len(es) != 1 || es[0].Seq != 3 {
		t.Fatalf("anchor: %v", es)
	}
}

// A live producer and a consumer that acks and compacts after every
// append (the pattern docs/RESTART.md allows while devrun runs, since both
// take <path>.lock per operation): every seq the consumer sees is new and
// increasing. Without the seq anchor in Compact this resets to 1 each time.
func TestCompactBetweenAppendsNeverReusesSeq(t *testing.T) {
	o := ob(t)
	lock := o.Path + ".lock"
	withLock := func(f func() error) {
		t.Helper()
		unlock, err := LockWait(lock, time.Second)
		if err != nil {
			t.Fatal(err)
		}
		defer unlock()
		if err := f(); err != nil {
			t.Fatal(err)
		}
	}
	var seen []int64
	for i := 0; i < 20; i++ {
		withLock(func() error {
			_, err := o.Append([]Entry{ent("s", fmt.Sprint(i), 0, 0, `{}`)}, 0)
			return err
		})
		withLock(func() error {
			live, _, err := o.Pending(0)
			if err != nil {
				return err
			}
			var keys []string
			for _, e := range live {
				seen = append(seen, e.Seq)
				keys = append(keys, e.Key)
			}
			if err := o.Ack(keys); err != nil {
				return err
			}
			_, err = o.Compact(1e9, 1) // drop every handled entry it may
			return err
		})
	}
	if len(seen) != 20 {
		t.Fatalf("consumer saw %d entries, want 20: %v", len(seen), seen)
	}
	for i := 1; i < len(seen); i++ {
		if seen[i] <= seen[i-1] {
			t.Fatalf("seq went backward or repeated: %v", seen)
		}
	}
}
