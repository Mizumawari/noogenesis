#!/usr/bin/env bash
# Persistent host: advance one logical agent by one tick per interval.
# Each tick is its own transaction, so a kill, reboot or VM suspension at any
# point is safe: the next run continues from the last committed tick.
# Usage: agent-loop.sh ROOT AGENT [INTERVAL_SECONDS]
set -euo pipefail
root="$1"; agent="$2"; every="${3:-60}"
while true; do
  now=$(python3 -m noogenesis.agent status --root "$root" --agent "$agent" | python3 -c 'import json,sys; print(json.load(sys.stdin)["tick"])')
  python3 -m noogenesis.agent tick --until $((now + 1)) --root "$root" --agent "$agent" >/dev/null \
    || echo "tick failed; see: noogenesis.agent status" >&2
  sleep "$every"
done
