#!/usr/bin/env bash
# Clean-host walkthrough of the agent runtime (offline, synthetic data, temp dir only):
# two independent agents with different compositions, idle proposals, a signed
# outcome, a custom component added to one agent, and status. Exits non-zero on failure.
set -euo pipefail
here="$(cd "$(dirname "$0")/.." && pwd)"
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
cd "$here"
ag() { python3 -m noogenesis.agent "$@" --root "$tmp/agents"; }

ag init --agent alice --composition examples/compositions/research-p3-p1.json >/dev/null
ag init --agent bob --composition examples/compositions/review-p2.json >/dev/null

python3 - "$tmp" <<'PY'
import json, sys
from noogenesis import hypotheses as H
snap, _ = H.make_world(3000, "base")
with open(sys.argv[1] + "/relations.jsonl", "w") as f:
    for o in snap.observations:
        f.write(json.dumps({"id": o.id, "kind": "evidence", "at": 0, "sensitivity": "internal",
                            "provenance": [], "body": {"type": "relation", "a": o.a, "b": o.b,
                            "sign": o.sign, "ctx": o.ctx.lower(), "strength": o.strength}}) + "\n")
with open(sys.argv[1] + "/items.jsonl", "w") as f:
    f.write(json.dumps({"id": "q1", "kind": "evidence", "at": 0, "sensitivity": "internal",
                        "provenance": ["notebook-3"], "body": {"type": "item", "item_kind": "question",
                        "subject": "latency", "claim": "Why did p99 latency rise last week?",
                        "created_at": -10, "stale_after": 2}}) + "\n")
    f.write(json.dumps({"id": "n1", "kind": "evidence", "at": 0, "sensitivity": "internal",
                        "provenance": [], "body": {"type": "note", "subject": "ops",
                        "claim": "the nightly job skipped two partitions"}}) + "\n")
PY

ag ingest "$tmp/relations.jsonl" --agent alice >/dev/null
ag ingest "$tmp/items.jsonl" --agent bob >/dev/null
ag tick --until 3 --agent alice >/dev/null
ag tick --until 3 --agent bob >/dev/null

pid=$(ag proposals --agent alice --claim demo | python3 -c 'import json,sys; print(json.load(sys.stdin)[0]["id"])')
printf '{"proposal_id":"%s","disposition":"verified","useful":true,"truth":"confirmed","resolves_item":false,"evidence_ref":"demo-check-1","revision":1}\n' "$pid" > "$tmp/outcome.jsonl"
ag sign "$tmp/outcome.jsonl" --agent alice > "$tmp/signed.jsonl"
ag submit "$tmp/signed.jsonl" --agent alice | grep -q '"applied": 1'
ag submit "$tmp/signed.jsonl" --agent alice | grep -q '"duplicate": 1'
! ag submit "$tmp/signed.jsonl" --agent bob 2>/dev/null | grep -q '"applied": 1'

ag register-component examples/components/note_review.json --agent bob >/dev/null
ag component add notes --ref note-review@0.1.0 --config '{"min_length": 10}' --agent bob >/dev/null
ag tick --until 4 --agent bob >/dev/null
ag status --agent alice | grep -q '"closed": 1'
ag status --agent bob | grep -q '"notes"'
echo "agent demo: ok"
