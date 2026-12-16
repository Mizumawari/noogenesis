"""Deterministic salience scoring and a leaky-integrator ignition scheduler.

Implements the toy integrator from docs/ARCHITECTURE.md:

    activation(t+1) = decay * activation(t) + weighted_external
                      + memory_reactivation - inhibition

per entity, with hysteresis, cooldown, a global quota and a separate
deterministic path for safety events that never consumes model budget.
Thresholds are experimental parameters, not biological measurements.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field

from .events import Event


@dataclass(frozen=True)
class Ignition:
    """A decision to spend one budgeted model call on an entity."""

    at: float
    entity: str
    trigger_ids: tuple[str, ...]
    activation: float


@dataclass(frozen=True)
class Alert:
    """A deterministic safety notification; costs no model call. Keeps the
    producer identity, sensitivity and tags (e.g. ``stale``, ``conflict``)
    of the triggering event so consumers can act on provenance."""

    at: float
    entity: str
    event_id: str
    type: str
    source: str = ""
    sensitivity: str = "public"
    tags: tuple[str, ...] = ()


@dataclass
class SalienceConfig:
    type_weights: dict[str, float] = field(default_factory=dict)
    default_weight: float = 0.0
    novelty_horizon: float = 600.0     # seconds over which repeats lose novelty
    tau: float = 120.0                 # activation decay time constant (s)
    threshold_on: float = 3.0          # ignite at or above this
    threshold_off: float = 1.0         # re-arm only after falling below this
    cooldown: float = 300.0            # min seconds between ignitions per entity
    quota: int = 10                    # max ignitions per quota_window
    quota_window: float = 3600.0
    inhibition: float = 0.0            # constant subtracted per event
    safety_types: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        if self.threshold_off >= self.threshold_on:
            raise ValueError("threshold_off must be below threshold_on (hysteresis)")
        if self.tau <= 0 or self.quota < 0 or self.quota_window <= 0:
            raise ValueError("tau, quota_window must be positive; quota >= 0")


class SalienceScorer:
    """score = weight(type) * magnitude * confidence * novelty.

    Novelty is 1 / (1 + recent repeats of the same key) inside the horizon,
    so a flapping signal loses influence instead of dominating attention.
    """

    PRUNE_EVERY = 1024

    def __init__(self, cfg: SalienceConfig) -> None:
        self.cfg = cfg
        self._seen: dict[str, deque[float]] = {}
        self._n = 0

    def __len__(self) -> int:
        return len(self._seen)

    def score(self, event: Event) -> float:
        w = self.cfg.type_weights.get(event.type, self.cfg.default_weight)
        if w == 0.0:
            return 0.0
        self._n += 1
        if self._n % self.PRUNE_EVERY == 0:        # bounded retention
            for k in [k for k, q in self._seen.items()
                      if not q or event.arrival - q[-1] > self.cfg.novelty_horizon]:
                del self._seen[k]
        q = self._seen.setdefault(event.key, deque())
        while q and event.arrival - q[0] > self.cfg.novelty_horizon:
            q.popleft()
        novelty = 1.0 / (1.0 + len(q))
        q.append(event.arrival)
        return w * event.magnitude * event.confidence * novelty


class IgnitionScheduler:
    """Per-entity leaky integration with hysteresis, cooldown and a quota."""

    def __init__(self, cfg: SalienceConfig) -> None:
        self.cfg = cfg
        self.scorer = SalienceScorer(cfg)
        self._act: dict[str, float] = {}
        self._t: dict[str, float] = {}
        self._armed: dict[str, bool] = {}
        self._last_fire: dict[str, float] = {}
        self._recent_triggers: dict[str, deque[str]] = {}
        self._fired: deque[float] = deque()
        self.ignitions: list[Ignition] = []
        self.alerts: list[Alert] = []
        self.suppressed_by_quota = 0
        self.last_decision = "idle"

    def activation(self, entity: str, now: float) -> float:
        a = self._act.get(entity, 0.0)
        t = self._t.get(entity, now)
        return a * math.exp(-(now - t) / self.cfg.tau)

    def feed(self, event: Event, memory_reactivation: float = 0.0) -> Ignition | None:
        now = event.arrival
        if event.type in self.cfg.safety_types:
            self.last_decision = "safety"
            self.alerts.append(Alert(now, event.entity, event.id, event.type,
                                     event.source, event.sensitivity, tuple(event.tags)))
            return None
        e = event.entity
        prior = self.activation(e, now)
        # Re-arm from the decayed prior activation *before* adding new input;
        # otherwise a strong event after a long quiet period would keep the
        # entity disarmed.
        if not self._armed.get(e, True) and prior < self.cfg.threshold_off:
            self._armed[e] = True
        a = max(0.0, prior + self.scorer.score(event) + memory_reactivation
                - self.cfg.inhibition)
        self._act[e], self._t[e] = a, now
        trig = self._recent_triggers.setdefault(e, deque(maxlen=8))
        trig.append(event.id)

        if not self._armed.get(e, True):
            self.last_decision = "rearm_wait"
            return None
        if a < self.cfg.threshold_on:
            self.last_decision = "below_threshold"
            return None
        if now - self._last_fire.get(e, -math.inf) < self.cfg.cooldown:
            self.last_decision = "cooldown"
            return None
        while self._fired and now - self._fired[0] >= self.cfg.quota_window:
            self._fired.popleft()
        if len(self._fired) >= self.cfg.quota:
            self.last_decision = "quota"
            self.suppressed_by_quota += 1
            return None

        ign = Ignition(now, e, tuple(trig), a)
        self.last_decision = "fired"
        self.ignitions.append(ign)
        self._fired.append(now)
        self._last_fire[e] = now
        # Hysteresis: stay disarmed until the decayed activation falls below
        # threshold_off. Activation is kept (not reset), so a burst that
        # continues does not re-ignite, while a new event after a quiet
        # period does.
        self._armed[e] = False
        trig.clear()
        return ign
