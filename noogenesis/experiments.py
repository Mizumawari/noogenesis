"""Command-line entry point for the P0 offline experiments.

    python -m noogenesis.experiments salience --seeds 20
    python -m noogenesis.experiments recombination --seeds 20
    python -m noogenesis.experiments all --seeds 20 --json results.json

No network, model or credentials are used.
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys

from . import recombination
from .evaluate import preprocess, safety_recall, score
from .policies import EventDrivenPolicy, PeriodicPolicy, SaliencePolicy
from .salience import SalienceConfig
from .synthetic import FixtureConfig, generate

WEIGHTS = {"major_anomaly": 1.0, "minor_anomaly": 1.0, "data_gap": 3.5}


def salience_config(threshold_on: float = 3.0) -> SalienceConfig:
    return SalienceConfig(
        type_weights=WEIGHTS, tau=120.0, threshold_on=threshold_on,
        threshold_off=threshold_on / 3.0,
        cooldown=300.0, quota=12, quota_window=3600.0,
        safety_types=frozenset({"safety_violation"}))


def run_salience(seeds: int, fixture: FixtureConfig | None = None,
                 threshold_on: float = 3.0) -> dict:
    fixture = fixture or FixtureConfig()
    cfg = salience_config(threshold_on)
    rows: dict[str, list] = {}
    safety: list[float] = []
    gap_hits = gap_total = 0
    for seed in range(seeds):
        raw, incidents = generate(seed, fixture)
        stream = preprocess(raw, fixture.heartbeat_interval, dedup_window=60.0)
        for inc in (i for i in incidents if i.kind == "gap"):
            gap_total += 1
            gap_hits += any(e.type == "data_gap" and inc.covers(e.entity, e.arrival)
                            for e in stream)
        c = SaliencePolicy(cfg)
        c_ign = c.run(stream, fixture.duration)
        safety.append(safety_recall(c.alerts, incidents))
        budget = max(1, len(c_ign))
        policies = [
            ("A_periodic_budget_matched",
             PeriodicPolicy(fixture.duration / budget, WEIGHTS)),
            ("A_periodic_300s", PeriodicPolicy(300.0, WEIGHTS)),
            ("B_event_major_and_gap",
             EventDrivenPolicy({"major_anomaly", "data_gap"}, cfg.quota, cfg.quota_window)),
            ("B_event_all",
             EventDrivenPolicy({"major_anomaly", "minor_anomaly", "data_gap"},
                               cfg.quota, cfg.quota_window)),
        ]
        results = [("C_salience", c_ign)] + [(n, p.run(stream, fixture.duration))
                                             for n, p in policies]
        for name, ign in results:
            rows.setdefault(name, []).append(score(name, ign, incidents))
    summary = {}
    for name, scores in rows.items():
        def ms(xs):
            xs = [x for x in xs if not math.isnan(x)]
            return [round(statistics.fmean(xs), 3) if xs else None,
                    round(statistics.pstdev(xs), 3) if len(xs) > 1 else 0.0]
        summary[name] = {
            "calls": ms([s.calls for s in scores]),
            "precision": ms([s.precision for s in scores]),
            "recall": ms([s.recall for s in scores]),
            "f1": ms([s.f1 for s in scores]),
            "latency_s": ms([s.mean_latency for s in scores]),
            "recall_by_kind": {k: round(sum(s.detected[k] for s in scores)
                                        / max(1, sum(s.totals[k] for s in scores)), 3)
                               for k in scores[0].totals},
        }
    summary["C_salience"]["safety_alert_recall"] = round(statistics.fmean(safety), 3)
    summary["deterministic_gap_event_rate"] = round(gap_hits / max(1, gap_total), 3)
    return {"seeds": seeds, "noise_rate_per_hour": fixture.noise_rate_per_hour,
            "threshold_on": threshold_on, "policies": summary}


def run_sweep(seeds: int, noises=(6.0, 30.0, 60.0), thresholds=(2.0, 3.0, 4.0)) -> list:
    """Robustness check: background noise rate x ignition threshold."""
    out = []
    for noise in noises:
        for th in thresholds:
            r = run_salience(seeds, FixtureConfig(noise_rate_per_hour=noise), th)
            row = {"noise_rate_per_hour": noise, "threshold_on": th}
            for name in ("C_salience", "A_periodic_budget_matched",
                         "B_event_major_and_gap"):
                p = r["policies"][name]
                row[name] = {k: p[k][0] for k in ("calls", "precision", "recall", "f1")}
            out.append(row)
    return out


def run_recombination(seeds: int, steps: int = 200) -> dict:
    out: dict[str, dict[str, list[float]]] = {}
    for seed in range(seeds):
        for mode in recombination.MODES:
            world = recombination.make_world(seed)
            r = recombination.run(world, mode, steps, seed)
            made = max(1, steps - r.empty)
            d = out.setdefault(mode, {k: [] for k in
                                      ("duplicate_rate", "novel", "distant_rate",
                                       "relevance_rate", "empty")})
            d["duplicate_rate"].append(r.duplicate_rate)
            d["novel"].append(r.novel)
            d["distant_rate"].append(r.distant / made)
            d["relevance_rate"].append(r.relevant / made)
            d["empty"].append(r.empty)
    return {"seeds": seeds, "steps": steps, "modes": {
        m: {k: [round(statistics.fmean(v), 3), round(statistics.pstdev(v), 3)]
            for k, v in d.items()} for m, d in out.items()}}


def _table(title: str, rows: dict, cols: list[str]) -> str:
    lines = [title, " | ".join(["name"] + cols)]
    for name, r in rows.items():
        if not isinstance(r, dict):
            continue
        cells = []
        for c in cols:
            v = r.get(c)
            cells.append(f"{v[0]} ± {v[1]}" if isinstance(v, list) else str(v))
        lines.append(" | ".join([name] + cells))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="noogenesis.experiments")
    ap.add_argument("which", choices=["salience", "recombination", "sweep", "all"])
    ap.add_argument("--noise", type=float, default=6.0,
                    help="background minor anomalies per entity per hour")
    ap.add_argument("--threshold", type=float, default=3.0)
    ap.add_argument("--seeds", type=int, default=20)
    ap.add_argument("--json", help="write full results to this path")
    a = ap.parse_args(argv)
    res = {}
    if a.which in ("salience", "all"):
        res["salience"] = run_salience(
            a.seeds, FixtureConfig(noise_rate_per_hour=a.noise), a.threshold)
        print(_table("salience (mean ± sd over seeds)", res["salience"]["policies"],
                     ["calls", "precision", "recall", "f1", "latency_s",
                      "recall_by_kind"]))
        pol = res["salience"]["policies"]
        print("C safety alert recall:", pol["C_salience"]["safety_alert_recall"])
        print("deterministic data_gap event rate:", pol["deterministic_gap_event_rate"])
    if a.which in ("recombination", "all"):
        res["recombination"] = run_recombination(a.seeds)
        print(_table("recombination (mean ± sd over seeds)",
                     res["recombination"]["modes"],
                     ["duplicate_rate", "novel", "distant_rate", "relevance_rate",
                      "empty"]))
    if a.which in ("sweep", "all"):
        res["sweep"] = run_sweep(a.seeds)
        print("sweep: noise/h, threshold -> F1 (calls) for C | A_budget | B_major_gap")
        for r in res["sweep"]:
            cells = [f"{r[n]['f1']} ({r[n]['calls']})" for n in
                     ("C_salience", "A_periodic_budget_matched", "B_event_major_and_gap")]
            print(f"{r['noise_rate_per_hour']:>5} {r['threshold_on']:>4} -> " + " | ".join(cells))
    if a.json:
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump(res, f, indent=2, ensure_ascii=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
