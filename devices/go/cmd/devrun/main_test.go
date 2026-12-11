package main

import (
	"bytes"
	"errors"
	"math"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
)

const cfgJSON = `{"max_hops": 2, "devices": [
 {"id": "wd", "kind": "watchdog", "params": {"expected_interval": 10, "tolerance": 3,
   "expected": [{"source": "hb", "entity": "b"}], "start": 0}},
 {"id": "sal", "kind": "integrator"}]}`

func setup(t *testing.T) flags {
	t.Helper()
	p := filepath.Join(t.TempDir(), "host.json")
	if err := os.WriteFile(p, []byte(cfgJSON), 0o600); err != nil {
		t.Fatal(err)
	}
	return flags{cfg: p, tick: 5, start: math.NaN(), end: math.NaN()}
}

func line(id string, at int, ent string) string {
	return `{"id":"` + id + `","source":"hb","observed_at":` + strconv.Itoa(at) +
		`,"type":"heartbeat","entity":"` + ent + `"}` + "\n"
}

func TestReplayDetectsTerminalOutageAndNeverStartedStream(t *testing.T) {
	f := setup(t)
	f.start, f.end = 0, 200
	in := line("1", 0, "a") + line("2", 10, "a") // then silence until end
	var out, errb bytes.Buffer
	if err := run(f, strings.NewReader(in), &out, &errb); err != nil {
		t.Fatal(err)
	}
	s := out.String()
	if !strings.Contains(s, `"entity":"b"`) || !strings.Contains(s, `"entity":"a"`) {
		t.Fatalf("expected gaps for a (terminal) and b (never started):\n%s", s)
	}
	if !strings.Contains(s, `"type":"escalation"`) {
		t.Fatalf("derived routing to integrator did not escalate:\n%s", s)
	}
}

func TestReplayRejectsOutOfOrderInput(t *testing.T) {
	f := setup(t)
	in := line("1", 20, "a") + line("2", 10, "a")
	var out, errb bytes.Buffer
	if err := run(f, strings.NewReader(in), &out, &errb); err == nil ||
		!strings.Contains(err.Error(), "sort input") {
		t.Fatalf("out-of-order input accepted: %v", err)
	}
}

type failWriter struct{}

func (failWriter) Write([]byte) (int, error) { return 0, errors.New("disk full") }

func TestWriteErrorsAreFatal(t *testing.T) {
	f := setup(t)
	f.start, f.end = 0, 200
	var errb bytes.Buffer
	err := run(f, strings.NewReader(line("1", 0, "a")), failWriter{}, &errb)
	if err == nil || !strings.Contains(err.Error(), "disk full") {
		t.Fatalf("write error swallowed: %v", err)
	}
}

func TestInvalidInputLineIsReported(t *testing.T) {
	f := setup(t)
	var out, errb bytes.Buffer
	err := run(f, strings.NewReader(`{"id":"x"}`+"\n"), &out, &errb)
	if err == nil || !strings.Contains(err.Error(), "line 1") {
		t.Fatalf("invalid line not reported: %v", err)
	}
}
