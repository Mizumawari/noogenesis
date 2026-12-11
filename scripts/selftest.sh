#!/usr/bin/env bash
# Local self-test for a host evaluating the Go kit. Offline; touches only a
# temporary directory; needs the devrun binary (built here if Go is present).
#
#   scripts/selftest.sh [path/to/devrun]
#
# Checks, on synthetic events: replay detects a stream that stops and one
# that never starts; a SIGKILL mid-run followed by -resume reproduces the
# uninterrupted output; a second writer on the same state is refused.
# This is not an operational validation of your host.
set -euo pipefail
here="$(cd "$(dirname "$0")/.." && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
devrun="${1:-}"
if [[ -z "$devrun" ]]; then
  command -v go >/dev/null || { echo "need Go or a devrun binary" >&2; exit 2; }
  (cd "$here/devices/go" && go build -o "$tmp/devrun" ./cmd/devrun)
  devrun="$tmp/devrun"
fi

cat > "$tmp/host.json" <<'JSON'
{"max_hops": 2, "devices": [
 {"id": "hb", "kind": "watchdog", "params": {"expected_interval": 10, "tolerance": 3, "start": 0,
   "expected": [{"source": "s", "entity": "a"}, {"source": "s", "entity": "never"}]}},
 {"id": "sal", "kind": "integrator"}]}
JSON
for t in $(seq 0 10 1000); do
  printf '{"id":"h%s","source":"s","observed_at":%s,"type":"heartbeat","entity":"a"}\n' "$t" "$t"
done > "$tmp/in.jsonl"

pass=0; fail=0
check() { if eval "$2"; then echo "PASS  $1"; pass=$((pass+1)); else echo "FAIL  $1"; fail=$((fail+1)); fi; }

"$devrun" -config "$tmp/host.json" -start 0 -end 1100 -state "$tmp/ref" -health /dev/null < "$tmp/in.jsonl" > "$tmp/ref.out"
check "never-started stream reported" "grep -q '\"entity\":\"never\"' $tmp/ref.out"
check "stream that stops at the end reported" "grep '\"type\":\"data_gap\"' $tmp/ref.out | grep -q '\"entity\":\"a\"'"
check "gap escalated without any model" "grep -q '\"type\":\"escalation\"' $tmp/ref.out"

set +e
"$devrun" -config "$tmp/host.json" -start 0 -end 1100 -state "$tmp/st" -checkpoint-every 20 \
  -crash-at event:57 -health /dev/null < "$tmp/in.jsonl" > "$tmp/a.out" 2>/dev/null
code=$?
set -e
check "process killed with SIGKILL (exit 137)" "[[ $code -eq 137 ]]"
"$devrun" -config "$tmp/host.json" -start 0 -end 1100 -state "$tmp/st" -resume -checkpoint-every 20 \
  -health "$tmp/health.json" < "$tmp/in.jsonl" > "$tmp/b.out"
sort -u "$tmp/a.out" "$tmp/b.out" > "$tmp/union"; sort -u "$tmp/ref.out" > "$tmp/refu"
check "resume after kill reproduces the uninterrupted output" "cmp -s $tmp/union $tmp/refu"
check "resume report present" "grep -q '\"resumed\": true' $tmp/health.json"
if command -v python3 >/dev/null; then
  check "component conformance (Python)" "(cd $here && python3 -m noogenesis.components conformance >/dev/null)"
  check "agent runtime walkthrough (two agents, signed outcome, custom component)" "bash $here/scripts/agent-demo.sh >/dev/null"
fi

if command -v flock >/dev/null; then
  ( flock -n 9 && sleep 2 ) 9>"$tmp/st/LOCK" &
  sleep 0.3
  set +e
  "$devrun" -config "$tmp/host.json" -state "$tmp/st" -resume -health /dev/null < /dev/null > /dev/null 2>"$tmp/lock.err"
  set -e
  check "second writer refused" "grep -q locked $tmp/lock.err"
  wait
fi
echo "selftest: $pass passed, $fail failed"
[[ $fail -eq 0 ]]
