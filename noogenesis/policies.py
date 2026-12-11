"""Invocation policies compared in ROADMAP P0.

Every policy sees the same event stream (after deduplication and
missing-data detection) and returns the ignitions it would have spent a
model call on. No model is actually called here; the harness measures
*when* attention is spent, not what a model would say.

A. PeriodicPolicy     -- ordinary scheduled invocation.
B. EventDrivenPolicy  -- invoke on every event of a watched type.
C. SaliencePolicy     -- leaky-integrator ignition (salience.py).
"""

from __future__ import annotations

from collections import deque
from typing import Iterable, Protocol

from .events import Event
from .salience import Alert, Ignition, IgnitionScheduler, SalienceConfig


class Policy(Protocol):
    name: str

    def run(self, events: Iterable[Event], end: float) -> list[Ignition]: ...


class _Quota:
    def __init__(self, quota: int, window: float) -> None:
        self.quota, self.window = quota, window
        self._fired: deque[float] = deque()

    def take(self, now: float) -> bool:
        while self._fired and now - self._fired[0] >= self.window:
            self._fired.popleft()
        if len(self._fired) >= self.quota:
            return False
        self._fired.append(now)
        return True


class PeriodicPolicy:
    """Wake every ``interval`` seconds and look at the entity with the most
    weighted activity since the last wake-up (a generous baseline: it is
    allowed to choose the busiest entity, not a random one)."""

    def __init__(self, interval: float, type_weights: dict[str, float]) -> None:
        self.name = f"A_periodic_{int(interval)}s"
        self.interval = interval
        self.type_weights = type_weights

    def run(self, events: Iterable[Event], end: float) -> list[Ignition]:
        out: list[Ignition] = []
        bucket: dict[str, float] = {}
        ids: dict[str, list[str]] = {}
        next_wake = self.interval
        for ev in events:
            while ev.arrival >= next_wake:
                self._wake(next_wake, bucket, ids, out)
                next_wake += self.interval
            w = self.type_weights.get(ev.type, 0.0) * ev.magnitude * ev.confidence
            if w > 0:
                bucket[ev.entity] = bucket.get(ev.entity, 0.0) + w
                ids.setdefault(ev.entity, []).append(ev.id)
        while next_wake <= end:
            self._wake(next_wake, bucket, ids, out)
            next_wake += self.interval
        return out

    @staticmethod
    def _wake(t, bucket, ids, out) -> None:
        if bucket:
            entity = max(sorted(bucket), key=lambda k: bucket[k])
            out.append(Ignition(t, entity, tuple(ids[entity][-8:]), bucket[entity]))
        bucket.clear()
        ids.clear()


class EventDrivenPolicy:
    """Invoke on each watched event at or above ``min_magnitude``, subject to
    the same quota as the salience policy."""

    def __init__(self, watched: set[str], quota: int, quota_window: float,
                 min_magnitude: float = 0.0) -> None:
        self.name = "B_event_driven"
        self.watched = watched
        self.min_magnitude = min_magnitude
        self._quota_args = (quota, quota_window)

    def run(self, events: Iterable[Event], end: float) -> list[Ignition]:
        quota = _Quota(*self._quota_args)
        out = []
        for ev in events:
            if ev.type in self.watched and ev.magnitude >= self.min_magnitude:
                if quota.take(ev.arrival):
                    out.append(Ignition(ev.arrival, ev.entity, (ev.id,), ev.magnitude))
        return out


class SaliencePolicy:
    def __init__(self, cfg: SalienceConfig) -> None:
        self.name = "C_salience"
        self.cfg = cfg
        self.alerts: list[Alert] = []
        self.suppressed_by_quota = 0

    def run(self, events: Iterable[Event], end: float) -> list[Ignition]:
        sched = IgnitionScheduler(self.cfg)
        for ev in events:
            sched.feed(ev)
        self.alerts = sched.alerts
        self.suppressed_by_quota = sched.suppressed_by_quota
        return sched.ignitions
