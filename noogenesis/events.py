"""Typed events, deduplication and missing-data detection.

All text fields are treated as data, never as instructions. Time is a float
number of seconds on a single replay clock so that experiments are
deterministic and independent of wall-clock time.
"""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, field
from typing import Iterable, Iterator

SCHEMA_VERSION = 1
SENSITIVITY_LEVELS = ("public", "internal", "restricted")


def _require_finite(name: str, value: float) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number: {value!r}")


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
        for name in ("id", "source", "type", "entity"):
            v = getattr(self, name)
            if not isinstance(v, str) or not v:
                raise ValueError(f"{name} must be a non-empty string")
        for name in ("observed_at", "magnitude", "confidence", "ingested_at", "ttl"):
            v = getattr(self, name)
            if v is None and name in ("ingested_at", "ttl"):
                continue
            _require_finite(name, v)
        if not isinstance(self.tags, tuple) or not all(isinstance(t, str) for t in self.tags):
            raise ValueError("tags must be a list of strings")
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
        """Strict parse shared with the Go kit (see schema/golden/)."""
        if not isinstance(d, dict):
            raise ValueError("event must be a JSON object")
        missing = [k for k in ("id", "source", "observed_at", "type", "entity") if k not in d]
        if missing:
            raise ValueError(f"missing required fields: {missing}")
        known = {k: d[k] for k in cls.__dataclass_fields__ if k in d}
        if "tags" in known:
            if not isinstance(known["tags"], list):
                raise ValueError("tags must be a list of strings")
            known["tags"] = tuple(known["tags"])
        if known.get("schema", SCHEMA_VERSION) != SCHEMA_VERSION:
            raise ValueError(f"unsupported schema: {known['schema']}")
        for k in ("ingested_at", "ttl"):
            if k in known and known[k] is None:
                del known[k]
        for k in ("evidence_ref", "dedup_key", "sensitivity"):
            if k in known and not isinstance(known[k], str):
                raise ValueError(f"{k} must be a string")
        return cls(**known)


def dump_jsonl(events: Iterable[Event], path: str) -> None:
    with open(path, "w", encoding="utf-8") as f:
        for e in events:
            f.write(json.dumps(e.to_dict(), ensure_ascii=False) + "\n")


def load_jsonl(path: str) -> list[Event]:
    with open(path, encoding="utf-8") as f:
        return [Event.from_dict(json.loads(line)) for line in f if line.strip()]


SENSITIVITY_RANK = {s: i for i, s in enumerate(SENSITIVITY_LEVELS)}


def most_restrictive(levels: Iterable[str]) -> str:
    """Derived events inherit the most restrictive sensitivity of their inputs."""
    return max(levels, key=SENSITIVITY_RANK.__getitem__, default="public")


class Deduplicator:
    """Suppress repeats of the same key within a time window.

    A flapping sensor that emits the same alert every few seconds should
    count once per window, not once per emission.
    """

    PRUNE_EVERY = 1024

    def __init__(self, window: float) -> None:
        _require_finite("window", window)
        if window <= 0:
            raise ValueError("window must be positive")
        self.window = window
        self._last: dict[str, float] = {}
        self._n = 0
        self.evicted = 0          # keys forgotten after their window passed

    def accept(self, event: Event) -> bool:
        self._n += 1
        if self._n % self.PRUNE_EVERY == 0:
            self._prune(event.arrival)
        last = self._last.get(event.key)
        if last is not None and event.arrival - last < self.window:
            return False
        self._last[event.key] = event.arrival
        return True

    def _prune(self, now: float) -> None:
        stale = [k for k, t in self._last.items() if now - t >= self.window]
        for k in stale:
            del self._last[k]
        self.evicted += len(stale)

    def __len__(self) -> int:
        return len(self._last)


class MissingDataDetector:
    """Turn the absence of heartbeats into explicit ``data_gap`` events.

    Absence is not the same as "nothing happened": a stream that stops must
    be reported, not silently treated as zero activity. Runs without any
    model call.

    Streams are tracked per (source, entity). Streams that are *expected*
    can be registered up front with a start time, so a source that never
    sends its first heartbeat is still reported.
    """

    def __init__(self, expected_interval: float, tolerance: float = 3.0,
                 expected: Iterable[tuple] = (), start: float = 0.0) -> None:
        for name, v in (("expected_interval", expected_interval), ("tolerance", tolerance),
                        ("start", start)):
            _require_finite(name, v)
        if expected_interval <= 0 or tolerance <= 1:
            raise ValueError("expected_interval > 0 and tolerance > 1 required")
        self.limit = expected_interval * tolerance
        _require_finite("limit", self.limit)
        self._last_seen: dict[tuple[str, str], float] = {}
        self._sens: dict[tuple[str, str], str] = {}
        self._open_gap: set[tuple[str, str]] = set()
        self._n = 0
        for stream in expected:
            self.expect(*stream[:2], start=start,
                        sensitivity=stream[2] if len(stream) > 2 else "public")

    def expect(self, source: str, entity: str, start: float,
               sensitivity: str = "public") -> None:
        """Register a stream that must start by ``start + limit``. Give the
        stream's classification so a gap on a restricted stream is itself
        restricted (its identity appears in the gap event)."""
        _require_finite("start", start)
        if sensitivity not in SENSITIVITY_LEVELS:
            raise ValueError(f"unknown sensitivity: {sensitivity}")
        key = (source, entity)
        self._last_seen.setdefault(key, start)
        self._sens[key] = most_restrictive([self._sens.get(key, "public"), sensitivity])

    def observe(self, event: Event) -> list[Event]:
        """Record a heartbeat; returns a ``data_recovered`` event if a gap closes."""
        key = (event.source, event.entity)
        self._sens[key] = most_restrictive([self._sens.get(key, "public"), event.sensitivity])
        out: list[Event] = []
        if key in self._open_gap:
            self._open_gap.discard(key)
            out.append(self._make("data_recovered", key, event.arrival, 0.0))
        self._last_seen[key] = event.arrival
        return out

    def tick(self, now: float) -> list[Event]:
        """Check all known streams at ``now``; emit one event per new gap."""
        _require_finite("now", now)
        out = []
        for key, last in sorted(self._last_seen.items()):
            if key not in self._open_gap and now - last > self.limit:
                self._open_gap.add(key)
                out.append(self._make("data_gap", key, now, now - last))
        return out

    def _make(self, type_: str, key: tuple[str, str], at: float, gap: float) -> Event:
        self._n += 1
        source, entity = key
        return Event(
            id=f"mdd-{self._n}",
            source="missing_data_detector",
            observed_at=at,
            type=type_,
            entity=entity,
            magnitude=1.0,
            evidence_ref=f"stream={source};gap_seconds={gap:.1f}",
            dedup_key=f"{type_}:{source}:{entity}",
            sensitivity=self._sens.get(key, "public"),
            tags=("health",),
        )


def merge_streams(*streams: Iterable[Event]) -> Iterator[Event]:
    """Merge already-materialised event lists by arrival time (stable)."""
    merged = [e for s in streams for e in s]
    merged.sort(key=lambda e: (e.arrival, e.id))
    return iter(merged)
