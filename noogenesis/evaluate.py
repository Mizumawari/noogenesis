"""Preprocessing pipeline and scoring against pre-registered incident labels."""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field, replace
from typing import Iterable

from .events import Deduplicator, Event, MissingDataDetector
from .salience import Alert, Ignition
from .synthetic import Incident


def preprocess(raw: list[Event], heartbeat_interval: float, dedup_window: float,
               tick: float = 15.0, gap_tolerance: float = 3.0, *,
               end: float | None = None, start: float = 0.0,
               expected: Iterable[tuple[str, str]] = (),
               safety_types: frozenset[str] = frozenset({"safety_violation"}),
               stats: dict | None = None) -> list[Event]:
    """Deterministic event pipeline; no model calls.

    Replay interval: events with ``start <= arrival <= end`` are processed;
    events outside it are excluded and counted (``before_start``,
    ``after_end``). Ticks run on the grid ``start + k * tick`` up to ``end``
    (default: last arrival + one tick), so a terminal outage is reported.

    - Out-of-order input is reordered explicitly (stable) and counted.
    - Ordinary events already stale on arrival (TTL) are dropped and counted.
    - Safety events are never dropped for staleness: they are delivered,
      tagged ``stale``, and counted as ``safety_stale``. They bypass generic
      deduplication; only an exact retransmission (same source and id) is
      suppressed, so different producers reusing an id are both delivered.
    - Heartbeats go to the missing-data detector; ``expected`` streams are
      registered at ``start``.
    """
    for name, v in (("tick", tick), ("start", start), ("heartbeat_interval", heartbeat_interval),
                    ("dedup_window", dedup_window)):
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            raise ValueError(f"{name} must be a finite number")
    if tick <= 0:
        raise ValueError("tick must be positive")
    if end is not None and (not math.isfinite(end) or end < start):
        raise ValueError("end must be finite and >= start")
    st = stats if stats is not None else {}
    st.update(reordered=0, stale_dropped=0, deduplicated=0, safety_repeats=0,
              safety_stale=0, before_start=0, after_end=0)
    for prev, cur in zip(raw, raw[1:]):
        if cur.arrival < prev.arrival:
            st["reordered"] += 1
    ordered = sorted(raw, key=lambda e: e.arrival)       # stable
    inside = []
    for e in ordered:
        if e.arrival < start:
            st["before_start"] += 1
        elif end is not None and e.arrival > end:
            st["after_end"] += 1
        else:
            inside.append(e)
    dedup = Deduplicator(dedup_window)
    mdd = MissingDataDetector(heartbeat_interval, gap_tolerance, expected, start)
    seen_safety: set[tuple[str, str]] = set()
    out: list[Event] = []
    next_tick = start + tick
    for e in inside:
        while e.arrival >= next_tick:
            out.extend(mdd.tick(next_tick))
            next_tick += tick
        if e.type in safety_types:
            if (e.source, e.id) in seen_safety:
                st["safety_repeats"] += 1
                continue
            seen_safety.add((e.source, e.id))
            if e.expired(e.arrival):
                st["safety_stale"] += 1
                e = replace(e, tags=tuple(e.tags) + ("stale",))
            out.append(e)
        elif e.expired(e.arrival):
            st["stale_dropped"] += 1
        elif e.type == "heartbeat":
            out.extend(mdd.observe(e))
        elif dedup.accept(e):
            out.append(e)
        else:
            st["deduplicated"] += 1
    last = inside[-1].arrival if inside else start
    stop = end if end is not None else last + tick
    while next_tick <= stop:
        out.extend(mdd.tick(next_tick))
        next_tick += tick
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
    redundant_calls: int = 0      # inside an incident window, but nothing new detected

    @property
    def detections(self) -> int:
        return sum(self.detected.values())

    @property
    def detections_per_call(self) -> float:
        return self.detections / self.calls if self.calls else 0.0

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
    its first covering ignition; a call covering several overlapping
    incidents credits all of them. True calls that detect nothing new are
    counted as ``redundant_calls``. Safety incidents are scored separately."""
    targets = [i for i in incidents if i.kind in kinds]
    s = Score(policy, len(ignitions), 0,
              {k: 0 for k in kinds}, {k: sum(i.kind == k for i in targets) for k in kinds})
    hit: set[str] = set()
    for ig in ignitions:
        covering = [i for i in targets if i.covers(ig.entity, ig.at)]
        if covering:
            s.true_calls += 1
        new = [inc for inc in covering if inc.id not in hit]
        if covering and not new:
            s.redundant_calls += 1
        for inc in new:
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
