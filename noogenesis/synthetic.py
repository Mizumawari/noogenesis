"""Seeded synthetic event streams with pre-registered incident labels.

The fixture is deliberately simple and fully described here so that
reviewers can judge which results follow from its design. It contains:

- heartbeats from every entity (zero salience weight on their own);
- background ``minor_anomaly`` noise at a Poisson rate per entity;
- a flapping sensor that repeats the same key (should be suppressed);
- labelled incidents of four kinds:
    strong        one ``major_anomaly`` of high magnitude
    weak_cluster  several ``minor_anomaly`` events from *different* sensors
                  on one entity within a short span, each individually weak
    gap           an entity's heartbeats stop for a while
    safety        one ``safety_violation`` (must take the deterministic path)
- unlabelled decoys: bursts from a single flapping key.

Caveat: the same author wrote this fixture and the salience policy. A win
on ``weak_cluster`` is a functional check that integration works, not
evidence that real incidents look like this.
"""

from __future__ import annotations

import random
from dataclasses import dataclass

from .events import Event

INCIDENT_KINDS = ("strong", "weak_cluster", "gap", "safety")


@dataclass(frozen=True)
class Incident:
    id: str
    kind: str
    entity: str
    start: float
    grace: float          # an ignition within [start, start + grace] counts

    def covers(self, entity: str, at: float) -> bool:
        return entity == self.entity and self.start <= at <= self.start + self.grace


@dataclass
class FixtureConfig:
    duration: float = 6 * 3600.0
    n_entities: int = 12
    heartbeat_interval: float = 30.0
    noise_rate_per_hour: float = 6.0       # background minor anomalies / entity
    n_incidents_per_kind: int = 5
    n_decoys: int = 5
    flapping_period: float = 20.0
    grace: float = 300.0
    gap_length: float = 900.0


def generate(seed: int, cfg: FixtureConfig | None = None
             ) -> tuple[list[Event], list[Incident]]:
    cfg = cfg or FixtureConfig()
    rng = random.Random(seed)
    ents = [f"e{i:02d}" for i in range(cfg.n_entities)]
    events: list[Event] = []
    incidents: list[Incident] = []
    n = 0

    def ev(t, type_, entity, mag=1.0, key="", source="sensor", tags=()):
        nonlocal n
        n += 1
        events.append(Event(id=f"s{seed}-{n}", source=source, observed_at=t,
                            type=type_, entity=entity, magnitude=mag,
                            dedup_key=key, tags=tags))

    # Incident placement: non-overlapping slots, away from the edges.
    kinds = [k for k in INCIDENT_KINDS for _ in range(cfg.n_incidents_per_kind)]
    rng.shuffle(kinds)
    slot = (cfg.duration - 1800.0) / (len(kinds) + cfg.n_decoys)
    starts = [900.0 + i * slot + rng.uniform(0, slot * 0.3)
              for i in range(len(kinds) + cfg.n_decoys)]
    rng.shuffle(starts)
    gaps: dict[str, list[tuple[float, float]]] = {e: [] for e in ents}

    for i, kind in enumerate(kinds):
        t0, ent = starts[i], rng.choice(ents)
        if kind == "strong":
            ev(t0, "major_anomaly", ent, rng.uniform(4.0, 6.0), key=f"major:{ent}")
            incidents.append(Incident(f"i{i}", kind, ent, t0, cfg.grace))
        elif kind == "weak_cluster":
            k = rng.randint(4, 6)
            for j in range(k):
                ev(t0 + j * rng.uniform(10, 20), "minor_anomaly", ent,
                   rng.uniform(0.8, 1.2), key=f"minor:{ent}:sensor{j}")
            incidents.append(Incident(f"i{i}", kind, ent, t0, cfg.grace))
        elif kind == "gap":
            # never overlap two gaps on one entity: they would merge into one
            margin = cfg.gap_length + 300.0
            free = [e for e in ents
                    if all(abs(t0 - a) > margin for a, _ in gaps[e])]
            ent = rng.choice(free)
            gaps[ent].append((t0, t0 + cfg.gap_length))
            incidents.append(Incident(f"i{i}", kind, ent, t0, cfg.gap_length))
        elif kind == "safety":
            ev(t0, "safety_violation", ent, 1.0, key=f"safety:{ent}")
            incidents.append(Incident(f"i{i}", kind, ent, t0, 60.0))

    # Decoys: one key flapping fast for a few minutes (not an incident).
    for j in range(cfg.n_decoys):
        t0, ent = starts[len(kinds) + j], rng.choice(ents)
        for r in range(30):
            ev(t0 + r * 6.0, "minor_anomaly", ent, 1.0, key=f"flap:{ent}")

    # Heartbeats (with gaps), background noise, and a permanent flapper.
    for ent in ents:
        t = rng.uniform(0, cfg.heartbeat_interval)
        while t < cfg.duration:
            if not any(a <= t < b for a, b in gaps[ent]):
                ev(t, "heartbeat", ent, 0.0, key=f"hb:{ent}", source="heartbeat")
            t += cfg.heartbeat_interval
        t = rng.expovariate(cfg.noise_rate_per_hour / 3600.0)
        while t < cfg.duration:
            ev(t, "minor_anomaly", ent, rng.uniform(0.3, 1.0),
               key=f"minor:{ent}:sensor{rng.randint(0, 5)}")
            t += rng.expovariate(cfg.noise_rate_per_hour / 3600.0)
    flapper = ents[-1]
    t = 0.0
    while t < cfg.duration:
        ev(t, "minor_anomaly", flapper, 0.9, key=f"flap:{flapper}:stuck")
        t += cfg.flapping_period

    events.sort(key=lambda e: (e.arrival, e.id))
    return events, incidents
