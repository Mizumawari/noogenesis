"""Typed events, deduplication and missing-data detection.

All text fields are treated as data, never as instructions. Time is a float
number of seconds on a single replay clock so that experiments are
deterministic and independent of wall-clock time.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Iterable, Iterator

SCHEMA_VERSION = 1
SENSITIVITY_LEVELS = ("public", "internal", "restricted")


@dataclass(frozen=True)
class Event:
    """A versioned observation (see docs/ARCHITECTURE.md, Minimal interface)."""

    id: str
    source: str
    observed_at: float
    type: str
    entity: str
    magnitude: float = 1.0
    confidence: float = 1.0
    ingested_at: float | None = None
    evidence_ref: str = ""
    ttl: float | None = None
    dedup_key: str = ""
    sensitivity: str = "public"
    tags: tuple[str, ...] = field(default_factory=tuple)
    schema: int = SCHEMA_VERSION

    def __post_init__(self) -> None:
        if not self.id:
            raise ValueError("event id is required")
        if not 0.0 <= self.confidence <= 1.0:
            raise ValueError(f"confidence out of range: {self.confidence}")
        if self.magnitude < 0:
            raise ValueError(f"magnitude must be non-negative: {self.magnitude}")
        if self.sensitivity not in SENSITIVITY_LEVELS:
            raise ValueError(f"unknown sensitivity: {self.sensitivity}")
        if self.ttl is not None and self.ttl <= 0:
            raise ValueError("ttl must be positive when given")

    @property
    def key(self) -> str:
        """Deduplication key; falls back to type and entity."""
        return self.dedup_key or f"{self.type}:{self.entity}"

    @property
    def arrival(self) -> float:
        return self.observed_at if self.ingested_at is None else self.ingested_at

    def expired(self, now: float) -> bool:
        return self.ttl is not None and now > self.observed_at + self.ttl

    def to_dict(self) -> dict:
        d = asdict(self)
        d["tags"] = list(self.tags)
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Event":
        known = {k: d[k] for k in cls.__dataclass_fields__ if k in d}
        if "tags" in known:
            known["tags"] = tuple(known["tags"])
        if known.get("schema", SCHEMA_VERSION) != SCHEMA_VERSION:
            raise ValueError(f"unsupported schema: {known['schema']}")
        return cls(**known)


def dump_jsonl(events: Iterable[Event], path: str) -> None:
    with open(path, "w", encoding="utf-8") as f:
        for e in events:
            f.write(json.dumps(e.to_dict(), ensure_ascii=False) + "\n")


def load_jsonl(path: str) -> list[Event]:
    with open(path, encoding="utf-8") as f:
        return [Event.from_dict(json.loads(line)) for line in f if line.strip()]


class Deduplicator:
    """Suppress repeats of the same key within a time window.

    A flapping sensor that emits the same alert every few seconds should
    count once per window, not once per emission.
    """

    def __init__(self, window: float) -> None:
        if window <= 0:
            raise ValueError("window must be positive")
        self.window = window
        self._last: dict[str, float] = {}

    def accept(self, event: Event) -> bool:
        last = self._last.get(event.key)
        if last is not None and event.arrival - last < self.window:
            return False
        self._last[event.key] = event.arrival
        return True


class MissingDataDetector:
    """Turn the absence of heartbeats into explicit ``data_gap`` events.

    Absence is not the same as "nothing happened": a stream that stops must
    be reported, not silently treated as zero activity. Runs without any
    model call.
    """

    def __init__(self, expected_interval: float, tolerance: float = 3.0) -> None:
        if expected_interval <= 0 or tolerance <= 1:
            raise ValueError("expected_interval > 0 and tolerance > 1 required")
        self.limit = expected_interval * tolerance
        self._last_seen: dict[str, float] = {}
        self._open_gap: set[str] = set()
        self._n = 0

    def observe(self, event: Event) -> list[Event]:
        """Record a heartbeat; returns a ``data_recovered`` event if a gap closes."""
        out: list[Event] = []
        if event.entity in self._open_gap:
            self._open_gap.discard(event.entity)
            out.append(self._make("data_recovered", event.entity, event.arrival, 0.0))
        self._last_seen[event.entity] = event.arrival
        return out

    def tick(self, now: float) -> list[Event]:
        """Check all known entities at time ``now``; emit one event per new gap."""
        out = []
        for entity, last in sorted(self._last_seen.items()):
            if entity not in self._open_gap and now - last > self.limit:
                self._open_gap.add(entity)
                out.append(self._make("data_gap", entity, now, now - last))
        return out

    def _make(self, type_: str, entity: str, at: float, gap: float) -> Event:
        self._n += 1
        return Event(
            id=f"mdd-{self._n}",
            source="missing_data_detector",
            observed_at=at,
            type=type_,
            entity=entity,
            magnitude=1.0,
            evidence_ref=f"gap_seconds={gap:.1f}",
            tags=("health",),
        )


def merge_streams(*streams: Iterable[Event]) -> Iterator[Event]:
    """Merge already-materialised event lists by arrival time (stable)."""
    merged = [e for s in streams for e in s]
    merged.sort(key=lambda e: (e.arrival, e.id))
    return iter(merged)
