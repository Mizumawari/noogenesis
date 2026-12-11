"""Preprocessing pipeline and scoring against pre-registered incident labels."""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field

from .events import Deduplicator, Event, MissingDataDetector
from .salience import Alert, Ignition
from .synthetic import Incident


def preprocess(raw: list[Event], heartbeat_interval: float, dedup_window: float,
               tick: float = 15.0, gap_tolerance: float = 3.0) -> list[Event]:
    """Deduplicate, route heartbeats to the missing-data detector and inject
    ``data_gap`` / ``data_recovered`` events. Deterministic; no model calls.
    Heartbeats themselves are not passed on to the policies."""
    dedup = Deduplicator(dedup_window)
    mdd = MissingDataDetector(heartbeat_interval, gap_tolerance)
    out: list[Event] = []
    next_tick = tick
    for e in raw:
        while e.arrival >= next_tick:
            out.extend(mdd.tick(next_tick))
            next_tick += tick
        if e.type == "heartbeat":
            out.extend(mdd.observe(e))
        elif dedup.accept(e):
            out.append(e)
    if raw:
        out.extend(mdd.tick(next_tick))
    out.sort(key=lambda e: (e.arrival, e.id))
    return out


@dataclass
class Score:
    policy: str
    calls: int
    true_calls: int
    detected: dict[str, int] = field(default_factory=dict)
    totals: dict[str, int] = field(default_factory=dict)
    latencies: list[float] = field(default_factory=list)

    @property
    def precision(self) -> float:
        return self.true_calls / self.calls if self.calls else 0.0

    @property
    def recall(self) -> float:
        tot = sum(self.totals.values())
        return sum(self.detected.values()) / tot if tot else 0.0

    @property
    def f1(self) -> float:
        p, r = self.precision, self.recall
        return 2 * p * r / (p + r) if p + r else 0.0

    @property
    def mean_latency(self) -> float:
        return statistics.fmean(self.latencies) if self.latencies else float("nan")


def score(policy: str, ignitions: list[Ignition], incidents: list[Incident],
          kinds: tuple[str, ...] = ("strong", "weak_cluster", "gap")) -> Score:
    """An ignition is *true* if it falls inside any labelled incident window
    for the same entity. Each incident counts as detected at most once, at
    its first covering ignition. Safety incidents are scored separately."""
    targets = [i for i in incidents if i.kind in kinds]
    s = Score(policy, len(ignitions), 0,
              {k: 0 for k in kinds}, {k: sum(i.kind == k for i in targets) for k in kinds})
    hit: set[str] = set()
    for ig in ignitions:
        covering = [i for i in targets if i.covers(ig.entity, ig.at)]
        if covering:
            s.true_calls += 1
        for inc in covering:
            if inc.id not in hit:
                hit.add(inc.id)
                s.detected[inc.kind] += 1
                s.latencies.append(ig.at - inc.start)
    return s


def safety_recall(alerts: list[Alert], incidents: list[Incident]) -> float:
    targets = [i for i in incidents if i.kind == "safety"]
    if not targets:
        return float("nan")
    found = {i.id for i in targets for a in alerts if i.covers(a.entity, a.at)}
    return len(found) / len(targets)
