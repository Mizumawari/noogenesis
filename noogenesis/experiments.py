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
from .policies import EventDrivenPolicy, PeriodicPolicy, RulePolicy, SaliencePolicy
from .salience import SalienceConfig
from .synthetic import FixtureConfig, generate

WEIGHTS = {"major_anomaly": 1.0, "minor_anomaly": 1.0, "data_gap": 3.5}


def salience_config(threshold_on: float = 3.0) -> SalienceConfig:
    return SalienceConfig(
        type_weights=WEIGHTS, tau=120.0, threshold_on=threshold_on,
        threshold_off=threshold_on / 3.0,
        cooldown=300.0, quota=12, quota_window=3600.0,
        safety_types=frozenset({"safety_violation"}))


TRAIN_SEEDS = range(1000, 1020)   # only used to fix the periodic budget


def _stream(seed: int, fixture: FixtureConfig, stats: dict | None = None):
    raw, incidents = generate(seed, fixture)
    entities = sorted({e.entity for e in raw})
    stream = preprocess(raw, fixture.heartbeat_interval, dedup_window=60.0,
                        end=fixture.duration, start=0.0,
                        expected=[("heartbeat", e) for e in entities], stats=stats)
    return stream, incidents


def _rules(cfg: SalienceConfig, window: float = 120.0, count: int = 4) -> RulePolicy:
    return RulePolicy({"major_anomaly": 3.0, "data_gap": 0.0}, {"minor_anomaly"},
                      window=window, count=count,
                      cooldown=cfg.cooldown, quota=cfg.quota,
                      quota_window=cfg.quota_window)


def train_budget(fixture: FixtureConfig, threshold_on: float = 3.0) -> int:
    """Calls per replay for the periodic baseline, fixed on training seeds
    only (never on the seeds it is evaluated on)."""
    cfg = salience_config(threshold_on)
    calls = [len(SaliencePolicy(cfg).run(_stream(s, fixture)[0], fixture.duration))
             for s in TRAIN_SEEDS]
    return max(1, round(statistics.fmean(calls)))


def run_salience(seeds: int, fixture: FixtureConfig | None = None,
                 threshold_on: float = 3.0, budget: int | None = None) -> dict:
    fixture = fixture or FixtureConfig()
    cfg = salience_config(threshold_on)
    budget = budget if budget is not None else train_budget(fixture, threshold_on)
    rows: dict[str, list] = {}
    safety: list[float] = []
    gap_hits = gap_total = 0
    pipe = {"reordered": 0, "stale_dropped": 0, "deduplicated": 0, "safety_repeats": 0}
    for seed in range(seeds):
        st: dict = {}
        stream, incidents = _stream(seed, fixture, st)
        for k in pipe:
            pipe[k] += st[k]
        for inc in (i for i in incidents if i.kind == "gap"):
            gap_total += 1
            gap_hits += any(e.type == "data_gap" and inc.covers(e.entity, e.arrival)
                            for e in stream)
        c = SaliencePolicy(cfg)
        results = [("C_salience", c.run(stream, fixture.duration))]
        safety.append(safety_recall(c.alerts, incidents))
        policies = [
            ("R_rules_rate", _rules(cfg)),
            ("A_periodic_train_budget", PeriodicPolicy(fixture.duration / budget, WEIGHTS)),
            ("A_periodic_300s", PeriodicPolicy(300.0, WEIGHTS)),
            ("B_event_major_and_gap",
             EventDrivenPolicy({"major_anomaly", "data_gap"}, cfg.quota, cfg.quota_window)),
            ("B_event_all",
             EventDrivenPolicy({"major_anomaly", "minor_anomaly", "data_gap"},
                               cfg.quota, cfg.quota_window)),
        ]
        results += [(n, p.run(stream, fixture.duration)) for n, p in policies]
        for name, ign in results:
            rows.setdefault(name, []).append(score(name, ign, incidents))

    def ms(xs):
        xs = [x for x in xs if not math.isnan(x)]
        return [round(statistics.fmean(xs), 3) if xs else None,
                round(statistics.pstdev(xs), 3) if len(xs) > 1 else 0.0]

    summary = {}
    for name, scores in rows.items():
        summary[name] = {
            "calls": ms([s.calls for s in scores]),
            "precision": ms([s.precision for s in scores]),
            "recall": ms([s.recall for s in scores]),
            "f1": ms([s.f1 for s in scores]),
            "latency_s": ms([s.mean_latency for s in scores]),
            "redundant_calls": ms([s.redundant_calls for s in scores]),
            "detections_per_call": ms([s.detections_per_call for s in scores]),
            "recall_by_kind": {k: round(sum(s.detected[k] for s in scores)
                                        / max(1, sum(s.totals[k] for s in scores)), 3)
                               for k in scores[0].totals},
        }
    summary["C_salience"]["safety_alert_recall"] = round(statistics.fmean(safety), 3)
    return {"seeds": seeds, "train_seeds": [TRAIN_SEEDS.start, TRAIN_SEEDS.stop - 1],
            "periodic_budget_from_train": budget,
            "noise_rate_per_hour": fixture.noise_rate_per_hour,
            "threshold_on": threshold_on,
            "deterministic_gap_event_rate": round(gap_hits / max(1, gap_total), 3),
            "pipeline": pipe, "policies": summary}


def run_budget_curve(seeds: int, budgets=(5, 10, 20, 40, 80),
                     fixture: FixtureConfig | None = None) -> list:
    """Periodic invocation at several predeclared budgets (actual calls reported)."""
    fixture = fixture or FixtureConfig()
    out = []
    for b in budgets:
        scores = []
        for seed in range(seeds):
            stream, incidents = _stream(seed, fixture)
            ign = PeriodicPolicy(fixture.duration / b, WEIGHTS).run(stream, fixture.duration)
            scores.append(score("A", ign, incidents))
        out.append({"budget": b,
                    "actual_calls": round(statistics.fmean(s.calls for s in scores), 2),
                    "recall": round(statistics.fmean(s.recall for s in scores), 3),
                    "f1": round(statistics.fmean(s.f1 for s in scores), 3)})
    return out


def run_sweep(seeds: int, noises=(6.0, 30.0, 60.0), thresholds=(2.0, 3.0, 4.0)) -> list:
    """Robustness check: background noise rate x ignition threshold."""
    out = []
    for noise in noises:
        for th in thresholds:
            r = run_salience(seeds, FixtureConfig(noise_rate_per_hour=noise), th)
            row = {"noise_rate_per_hour": noise, "threshold_on": th}
            for name in ("C_salience", "R_rules_rate", "A_periodic_train_budget",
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


def _mean_f1(policy_factory, seeds, fixture: FixtureConfig) -> tuple[float, float]:
    scores = []
    for seed in seeds:
        stream, incidents = _stream(seed, fixture)
        scores.append(score("x", policy_factory().run(stream, fixture.duration), incidents))
    return (round(statistics.fmean(s.f1 for s in scores), 3),
            round(statistics.fmean(s.calls for s in scores), 2))


def run_tuned_sweep(test_seeds: int, noises=(6.0, 30.0, 60.0),
                    train=range(1000, 1010)) -> list:
    """Fairer robustness check: each policy's free parameters are chosen on
    training seeds for each noise level, then evaluated once on test seeds."""
    out = []
    for noise in noises:
        fx = FixtureConfig(noise_rate_per_hour=noise)
        c_grid = [2.0, 3.0, 4.0, 5.0, 6.0]
        r_grid = [(w, n) for w in (60.0, 120.0) for n in (3, 4, 5, 6)]
        c_best = max(c_grid, key=lambda th: _mean_f1(
            lambda: SaliencePolicy(salience_config(th)), train, fx)[0])
        base = salience_config()
        r_best = max(r_grid, key=lambda wn: _mean_f1(
            lambda: _rules(base, *wn), train, fx)[0])
        test = range(test_seeds)
        c_f1, c_calls = _mean_f1(lambda: SaliencePolicy(salience_config(c_best)), test, fx)
        r_f1, r_calls = _mean_f1(lambda: _rules(base, *r_best), test, fx)
        out.append({"noise_rate_per_hour": noise,
                    "C_salience": {"threshold_on": c_best, "f1": c_f1, "calls": c_calls},
                    "R_rules_rate": {"window": r_best[0], "count": r_best[1],
                                     "f1": r_f1, "calls": r_calls}})
    return out


def _table(title: str, rows: dict, cols: list[str]) -> str:
    lines = [title, " | ".join(["name"] + cols)]
    for name, r in rows.items():
        if not isinstance(r, dict):
            continue
        cells = []
        for c in cols:
            v = r.get(c)
            cells.append(f"{v[0]} [{v[1]}, {v[2]}]" if isinstance(v, list) and len(v) == 3
                         else f"{v[0]} ± {v[1]}" if isinstance(v, list) else str(v))
        lines.append(" | ".join([name] + cells))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="noogenesis.experiments")
    ap.add_argument("which", choices=["salience", "recombination", "sweep", "tuned", "feedback", "gbc", "p3", "all"])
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
        r = res["salience"]
        print(_table("salience (test seeds, mean ± sd)", r["policies"],
                     ["calls", "precision", "recall", "f1", "latency_s",
                      "redundant_calls", "recall_by_kind"]))
        print("periodic budget fixed on train seeds:", r["periodic_budget_from_train"])
        print("C safety alert recall:", r["policies"]["C_salience"]["safety_alert_recall"])
        print("deterministic data_gap event rate:", r["deterministic_gap_event_rate"])
        print("pipeline counts:", r["pipeline"])
        res["budget_curve"] = run_budget_curve(a.seeds)
        print("periodic budget curve:", res["budget_curve"])
    if a.which in ("recombination", "all"):
        res["recombination"] = run_recombination(a.seeds)
        print(_table("recombination (mean ± sd over seeds)",
                     res["recombination"]["modes"],
                     ["duplicate_rate", "novel", "distant_rate", "relevance_rate",
                      "empty"]))
    if a.which in ("sweep", "all"):
        res["sweep"] = run_sweep(a.seeds)
        print("sweep: noise/h, threshold -> F1 (calls) for C | R_rules | A_train | B_major_gap")
        for r in res["sweep"]:
            cells = [f"{r[n]['f1']} ({r[n]['calls']})" for n in
                     ("C_salience", "R_rules_rate", "A_periodic_train_budget",
                      "B_event_major_and_gap")]
            print(f"{r['noise_rate_per_hour']:>5} {r['threshold_on']:>4} -> " + " | ".join(cells))
    if a.which in ("tuned", "all"):
        res["tuned_sweep"] = run_tuned_sweep(a.seeds)
        print("tuned on train seeds, evaluated on test seeds:")
        for r in res["tuned_sweep"]:
            print(r)
    if a.which in ("feedback", "all"):
        from . import feedback
        res["feedback"] = feedback.run(a.seeds)
        for world in feedback.WORLDS:
            fw = res["feedback"][world]
            tag = " [held-out]" if world in feedback.HELD_OUT else ""
            print(_table(f"feedback loop, {world} world{tag}", fw["policies"],
                         ["recall", "precision", "stale_share", "recall_minus_A"]))
            print(f"C_guard - C recall (mean, 95% CI): {fw['C_guard_minus_C_recall']}")
            print(f"C_noexplore - G_dUCB recall (mean, 95% CI): {fw['C_noexplore_minus_G_recall']}")
    if a.which in ("gbc", "all"):
        from . import gbc
        res["gbc"] = gbc.run(range(1000, 1000 + a.seeds))
        for name, cond in res["gbc"]["conditions"].items():
            print(_table(f"offline GBC scheduling, {name}", cond["generators"],
                         ["proposed", "useful", "precision", "coverage", "scanned_per_tick",
                          "work_per_tick", "cpu_ms_per_run"]))
            for key, v in cond.items():
                if key.endswith("_useful") or key == "indexed_equals_gbc":
                    print(f"{key}: {v}")
        print("peak KiB, one large run:", res["gbc"]["peak_kib_large_one_run"])
    if a.which in ("p3", "all"):
        from . import hypotheses
        res["p3"] = hypotheses.run(range(3000, 3000 + a.seeds))
        for name, cond in res["p3"]["conditions"].items():
            print(_table(f"P3 recombination, {name} (template-reachable true "
                         f"{cond['template_reachable_true']}, union over methods "
                         f"{cond['union_new_true_all_methods']})", cond["generators"],
                         ["proposed", "new_true", "new_false", "not_new", "precision",
                          "rank_auc", "work"]))
            for key in ("bounded_minus_two_hop_new_true", "bounded_minus_pairwise_filtered_new_true",
                        "bounded_minus_pairwise_filtered_new_false"):
                print(f"{key}: {cond[key]}")
    if a.json:
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump(res, f, indent=2, ensure_ascii=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
