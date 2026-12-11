"""Cross-language check: Go watchdog vs Python MissingDataDetector.

    python -I tests/cross/check_watchdog.py PATH_TO_DEVRUN [--seeds 20]

Generates the seeded fixtures with the Python package, runs them through
the Go `devrun` binary, and requires identical data_gap / data_recovered
events (entity, time, evidence_ref, dedup_key, sensitivity). Exits non-zero
on any difference.
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from noogenesis.evaluate import preprocess  # noqa: E402
from noogenesis.events import dump_jsonl  # noqa: E402
from noogenesis.synthetic import FixtureConfig, generate  # noqa: E402

FIELDS = ("type", "entity", "observed_at", "evidence_ref", "dedup_key", "sensitivity")


def key(d):
    return tuple(round(d[f], 6) if f == "observed_at" else d.get(f, "") for f in FIELDS)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("devrun")
    ap.add_argument("--seeds", type=int, default=20)
    a = ap.parse_args()
    fx = FixtureConfig()
    total = mismatched = 0
    with tempfile.TemporaryDirectory() as d:
        for seed in range(a.seeds):
            raw, _ = generate(seed, fx)
            ents = sorted({e.entity for e in raw})
            py = [e.to_dict() for e in preprocess(
                raw, fx.heartbeat_interval, 60.0, tick=15.0, end=fx.duration,
                start=0.0, expected=[("heartbeat", x) for x in ents])
                if e.type in ("data_gap", "data_recovered")]
            cfg = {"devices": [{"id": "wd", "kind": "watchdog", "params": {
                "expected_interval": fx.heartbeat_interval, "tolerance": 3.0,
                "start": 0.0, "expected": [{"source": "heartbeat", "entity": x} for x in ents]}}]}
            cfg_path, ev_path = os.path.join(d, "host.json"), os.path.join(d, f"{seed}.jsonl")
            with open(cfg_path, "w") as f:
                json.dump(cfg, f)
            dump_jsonl(raw, ev_path)
            with open(ev_path) as f:
                res = subprocess.run([a.devrun, "-config", cfg_path, "-tick", "15",
                                      "-start", "0", "-end", str(fx.duration),
                                      "-health", os.devnull],
                                     stdin=f, capture_output=True, text=True, check=True)
            go = [json.loads(l) for l in res.stdout.splitlines()]
            p, g = sorted(map(key, py)), sorted(map(key, go))
            total += len(p)
            if p != g:
                mismatched += 1
                print(f"seed {seed}: python-only {sorted(set(p) - set(g))[:3]} "
                      f"go-only {sorted(set(g) - set(p))[:3]}")
    print(f"{a.seeds} seeds, {total} watchdog events, {mismatched} seeds differ")
    return 1 if mismatched or total == 0 else 0


if __name__ == "__main__":
    sys.exit(main())
