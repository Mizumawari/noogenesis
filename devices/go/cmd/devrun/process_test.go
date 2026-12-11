//go:build unix

package main

// Real process-kill tests: the devrun binary is built and run as a child
// process, killed with SIGKILL (by itself, at a controlled commit stage,
// or by the parent mid-stream), then resumed in a fresh process. These are
// real OS kills of a local process, not power loss.

import (
	"bytes"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
	"testing"

	"github.com/Mizumawari/noogenesis/devices/go/persist"
)

func buildDevrun(t *testing.T) string {
	t.Helper()
	bin := filepath.Join(t.TempDir(), "devrun")
	out, err := exec.Command("go", "build", "-o", bin, ".").CombinedOutput()
	if err != nil {
		t.Skipf("cannot build devrun: %v\n%s", err, out)
	}
	return bin
}

type procResult struct {
	events []map[string]any
	killed bool
	err    error
	stderr string
}

func runProc(t *testing.T, bin string, args []string, input string) procResult {
	t.Helper()
	cmd := exec.Command(bin, args...)
	cmd.Stdin = strings.NewReader(input)
	var out, errb bytes.Buffer
	cmd.Stdout, cmd.Stderr = &out, &errb
	err := cmd.Run()
	r := procResult{err: err, stderr: errb.String()}
	if ee, ok := err.(*exec.ExitError); ok {
		if ws, ok := ee.Sys().(syscall.WaitStatus); ok && ws.Signaled() && ws.Signal() == syscall.SIGKILL {
			r.killed, r.err = true, nil
		}
	}
	for _, l := range strings.Split(out.String(), "\n") {
		if strings.TrimSpace(l) == "" {
			continue
		}
		var m map[string]any
		if json.Unmarshal([]byte(l), &m) != nil {
			t.Fatalf("partial or invalid output line %q", l) // a killed writer must not leave half lines
		}
		r.events = append(r.events, m)
	}
	return r
}

func outboxSet(t *testing.T, path string) map[string]string {
	t.Helper()
	es, err := (persist.Outbox{Path: path, AcksPath: path + ".acks"}).Entries()
	if err != nil {
		t.Fatal(err)
	}
	m := map[string]string{}
	for _, e := range es {
		if _, dup := m[e.Key]; dup {
			t.Fatalf("duplicate outbox key %s", e.Key)
		}
		var v any
		json.Unmarshal(e.Event, &v)
		b, _ := json.Marshal(v)
		m[e.Key] = string(b)
	}
	return m
}

func TestSIGKILLAtCommitBoundariesAndMidStream(t *testing.T) {
	bin := buildDevrun(t)
	input := stream(true)
	cfg := writeCfg(t, restartCfg)
	args := func(state, ob string) []string {
		return []string{"-config", cfg, "-tick", "5", "-start", "0", "-state", state,
			"-outbox", ob, "-checkpoint-every", "30", "-health", os.DevNull}
	}
	refDir := t.TempDir()
	ref := runProc(t, bin, args(filepath.Join(refDir, "s"), filepath.Join(refDir, "o.jsonl")), input)
	if ref.err != nil || ref.killed {
		t.Fatalf("reference run: %v %s", ref.err, ref.stderr)
	}
	want := map[string]string{}
	for _, e := range ref.events {
		want[keyOf(e)] = norm(e)
	}
	refState, _ := persist.Load(filepath.Join(refDir, "s"))
	refOutbox := outboxSet(t, filepath.Join(refDir, "o.jsonl"))
	if len(refOutbox) == 0 {
		t.Fatal("reference produced no escalations; test would be vacuous")
	}

	points := []string{"after-outbox:2", "after-generation:3", "after-commit:4", "event:57", "event:161",
		"after-generation:1", "after-outbox:6"}
	for _, p := range points {
		dir := t.TempDir()
		st, ob := filepath.Join(dir, "s"), filepath.Join(dir, "o.jsonl")
		first := runProc(t, bin, append(args(st, ob), "-crash-at", p), input)
		if !first.killed {
			t.Fatalf("%s: process was not killed (err %v)", p, first.err)
		}
		second := runProc(t, bin, append(args(st, ob), "-resume"), input)
		if second.err != nil {
			t.Fatalf("%s: resume failed: %v\n%s", p, second.err, second.stderr)
		}
		got, dups := map[string]string{}, 0
		for _, e := range append(first.events, second.events...) {
			k, v := keyOf(e), norm(e)
			if prev, ok := got[k]; ok {
				if prev != v {
					t.Fatalf("%s: %s re-emitted with a different payload", p, k)
				}
				dups++
				continue
			}
			got[k] = v
		}
		if !equalMaps(got, want) {
			missing := 0
			for k := range want {
				if _, ok := got[k]; !ok {
					missing++
				}
			}
			t.Fatalf("%s: outputs differ from the reference (%d missing, %d got, %d want)", p, missing, len(got), len(want))
		}
		final, err := persist.Load(st)
		if err != nil {
			t.Fatalf("%s: %v", p, err)
		}
		for id, data := range refState.States {
			if !bytes.Equal(final.States[id], data) {
				t.Fatalf("%s: final state of %s differs", p, id)
			}
		}
		if !equalMaps(outboxSet(t, ob), refOutbox) {
			t.Fatalf("%s: outbox differs from the reference", p)
		}
		t.Logf("%-20s killed; resumed; %d outputs equal to reference, %d re-emitted with identical payloads", p, len(got), dups)
	}
}

func TestParentSIGKILLWhileRunning(t *testing.T) {
	bin := buildDevrun(t)
	cfg := writeCfg(t, restartCfg)
	dir := t.TempDir()
	st := filepath.Join(dir, "s")
	cmd := exec.Command(bin, "-config", cfg, "-live", "-tick", "0.01", "-state", st,
		"-checkpoint-every", "1", "-health", os.DevNull)
	stdin, _ := cmd.StdinPipe()
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	for i := 0; i < 5; i++ {
		fmt.Fprintf(stdin, `{"id":"h%d","source":"hb","observed_at":%d,"type":"heartbeat","entity":"a"}`+"\n", i, i)
	}
	// wait until a generation is committed, then kill from outside
	for i := 0; i < 200; i++ {
		if l, err := persist.Load(st); err == nil && l.Manifest.Cursor.Events >= 3 {
			break
		}
		exec.Command("sleep", "0.01").Run()
	}
	cmd.Process.Signal(syscall.SIGKILL)
	err := cmd.Wait()
	ws, _ := err.(*exec.ExitError).Sys().(syscall.WaitStatus)
	if !ws.Signaled() {
		t.Fatalf("not killed: %v", err)
	}
	l, err := persist.Load(st)
	if err != nil || l.Manifest.Cursor.Events < 3 {
		t.Fatalf("state after external kill: %+v %v", l, err)
	}
	// the lock died with the process: a fresh process can take over at once
	r := runProc(t, bin, []string{"-config", cfg, "-live", "-tick", "0.01", "-state", st, "-resume",
		"-health", os.DevNull}, "")
	if r.err != nil {
		t.Fatalf("resume after external kill: %v %s", r.err, r.stderr)
	}
}
