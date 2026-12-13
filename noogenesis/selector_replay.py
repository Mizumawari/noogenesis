"""Offline paired replay of the P1 selector (issue #5).

Run with python -m noogenesis.selector_replay. Only the selector is exercised.
The evaluator keeps labels and review availability out of the proposal body.
No hosts, models, credentials or changes to the component registry.
"""

from __future__ import annotations

import heapq
import json
import random
from dataclasses import dataclass, field

from .components import Registry
from .feedback import _DUCB, _paired_ci

WORLDS = ("stable", "drift", "uninformative", "inverted")
POLICIES = ("fixed", "priority", "reset", "p1", "blend", "ducb")
SEEDS = range(5100, 5120)
TICKS, OFFER, BUDGET = 100, 6, 2


@dataclass(frozen=True)
class Batch:
    proposals: tuple[dict, ...]
    # Evaluator only. Copies = 0 models a missing review, 2 a redelivery.
    labels: dict[str, bool]
    copies: dict[str, int]


def fixture(seed: int, world: str, ticks: int = TICKS) -> list[Batch]:
    if world not in WORLDS:
        raise ValueError(world)
    rng = random.Random(seed)
    topics = [f"t{i}" for i in range(12)]
    history = []
    active = set()
    for tick in range(1, ticks + 1):
        if (tick - 1) % 20 == 0:
            # Draw even in the stable world to preserve paired input schedules.
            pool = set(rng.sample(topics, 3))
            if tick == 1 or world == "drift":
                active = pool
        proposals, labels, copies = [], {}, {}
        for i in range(OFFER):
            pid = f"offline.replay.t{tick}.synthetic.{i}"
            topic = rng.choice(topics)
            cue, draw, delivery = rng.random(), rng.random(), rng.random()
            signal = {"uninformative": 0.5, "inverted": 1 - cue}.get(world, cue)
            probability = 0.02 + 0.4 * (topic in active) + 0.4 * signal**3
            proposals.append({"id": pid, "target": pid, "body": {"topic": topic, "rank_score": cue}})
            labels[pid] = draw < probability
            copies[pid] = 0 if delivery < 0.1 else 2 if delivery < 0.2 else 1
        history.append(Batch(tuple(proposals), labels, copies))
    return history


def new_p1():
    return Registry().create("p1-interest@1.0.0", {}, "offline")


def select(policy, proposals, tick, p1, ducb):
    """Score the current offers using only information available at this tick."""
    if policy in ("reset", "p1"):
        return p1.select(proposals, BUDGET, tick)
    if policy == "fixed":
        # First eligible in arrival order, falling back to the remaining offers.
        return sorted(proposals, key=lambda p: p["body"]["rank_score"] < 0.75)[:BUDGET]

    def priority(p):
        topic, score = p["body"]["topic"], p["body"]["rank_score"]
        if policy == "blend":
            # A memory bonus above 1 would overwhelm the entire local score range.
            score += min(p1.st.weight(topic, tick), 1.0)
        elif policy == "ducb":
            score += ducb.bonus(topic, tick)
        return -score, p["id"]

    return heapq.nsmallest(BUDGET, proposals, key=priority)


@dataclass
class Replay:
    positives: int = 0
    hits: int = 0
    confirmed: int = 0
    missing: int = 0
    redelivered: int = 0
    chosen: list[str] = field(default_factory=list)


def replay(policy: str, history: list[Batch], reload_every: int = 0) -> Replay:
    if policy not in POLICIES:
        raise ValueError(policy)
    result = Replay()
    p1 = new_p1() if policy in ("p1", "blend") else None
    ducb = _DUCB() if policy == "ducb" else None
    for tick, batch in enumerate(history, 1):
        if policy == "reset":
            p1 = new_p1()
        chosen = select(policy, batch.proposals, tick, p1, ducb)
        ids = [p["id"] for p in chosen]
        if len(ids) != BUDGET or len(set(ids)) != BUDGET:
            raise ValueError("expected exactly two distinct selections")
        result.chosen.extend(ids)
        result.positives += sum(batch.labels.values())
        # Only selected offers have feedback. All choices at t precede any review at t+1.
        for p in chosen:
            pid = p["id"]
            ok, copies = batch.labels[pid], batch.copies[pid]
            result.hits += ok
            if not copies:
                result.missing += 1
                continue
            result.confirmed += ok
            result.redelivered += copies - 1
            truth = "confirmed" if ok else "refuted"
            if p1 is not None:
                for _ in range(copies):
                    p1.observe(p, {"disposition": "verified", "truth": truth,
                                   "evidence_ref": pid, "at": tick + 1})
            elif ducb is not None:
                # This control receives one update per reviewed ID, even on redelivery.
                ducb.update(p["body"]["topic"], truth, tick + 1)
        if p1 is not None and reload_every and tick % reload_every == 0:
            state = json.loads(json.dumps(p1.state(), allow_nan=False))
            p1 = new_p1()
            p1.load(state)
    return result


def run() -> dict:
    report = {"seeds": [SEEDS.start, SEEDS.stop - 1], "ticks": TICKS,
              "offer": OFFER, "budget": BUDGET, "worlds": {}}
    for world in WORLDS:
        runs = {policy: [] for policy in POLICIES}
        for seed in SEEDS:
            history = fixture(seed, world)
            for policy in POLICIES:
                runs[policy].append(replay(policy, history))
        rows = {}
        for policy, rs in runs.items():
            hits = sum(r.hits for r in rs)
            positives = sum(r.positives for r in rs)
            spent = sum(len(r.chosen) for r in rs)
            rows[policy] = {
                "hits": hits, "missed": positives - hits, "examined": spent,
                "recall": round(hits / positives, 4) if positives else None,
                "precision": round(hits / spent, 4),
                "confirmed": sum(r.confirmed for r in rs),
                "missing_reviews": sum(r.missing for r in rs),
                "redelivered_reviews": sum(r.redelivered for r in rs),
                "blend_minus_policy_hits_per_seed": _paired_ci(
                    [a.hits - b.hits for a, b in zip(runs["blend"], rs)]),
            }
        report["worlds"][world] = rows
    return report


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
