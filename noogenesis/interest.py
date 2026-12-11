"""Typed outcomes and a persistent, restart-safe interest state.

This is the smallest piece of the "persistent feedback loop" proposed in
issue #5: an outcome of processing a stimulus updates a per-individual
state (interests and open questions), and that state changes what is
selected next. It is kept separate from the escalation outbox: an outbox
ack means "delivered", an outcome records what was found.

Nothing here calls a model. State is a small JSON document written
atomically, so an individual can be stopped and resumed.
"""

from __future__ import annotations

import json
import math
import os
import tempfile
from dataclasses import asdict, dataclass, field

STATE_VERSION = 1
DISPOSITIONS = ("processed", "rejected", "expired")
RESULTS = ("confirmed", "refuted", "inconclusive")


@dataclass(frozen=True)
class Outcome:
    """What processing one stimulus produced.

    ``origin`` is the (source, id) of the triggering event. ``result`` is
    only meaningful when ``disposition`` is ``processed``; a verified
    finding is ``confirmed`` or ``refuted``, anything weaker is
    ``inconclusive``. Information value is recorded as predicted (when the
    stimulus was selected) and observed (after processing).
    """

    origin: tuple[str, str]
    topic: str
    at: float
    disposition: str
    result: str = "inconclusive"
    info_predicted: float = 0.0
    info_observed: float = 0.0
    evidence_ref: str = ""
    follow_up: str = ""
    version: int = STATE_VERSION

    def __post_init__(self) -> None:
        if self.disposition not in DISPOSITIONS:
            raise ValueError(f"unknown disposition: {self.disposition}")
        if self.result not in RESULTS:
            raise ValueError(f"unknown result: {self.result}")
        for v in (self.at, self.info_predicted, self.info_observed):
            if not math.isfinite(v):
                raise ValueError("numbers must be finite")
        if not self.topic or len(self.origin) != 2:
            raise ValueError("topic and (source, id) origin required")


@dataclass
class Interest:
    weight: float = 0.0
    confirmed: int = 0
    refuted: int = 0
    last_updated: float = 0.0
    open_question: bool = False


@dataclass
class InterestState:
    """Per-individual interests with exponential decay.

    - ``confirmed`` raises a topic's weight and opens a question on it;
    - ``refuted`` lowers it; ``inconclusive`` changes little;
    - weights decay with half-life ``half_life`` (event clock), so old
      interests fade unless renewed;
    - at most ``max_topics`` are kept (lowest weight evicted).
    """

    agent_id: str
    half_life: float = 200.0
    gain_confirmed: float = 1.0
    gain_refuted: float = -0.5
    gain_inconclusive: float = 0.05
    max_topics: int = 256
    topics: dict[str, Interest] = field(default_factory=dict)
    updates: int = 0
    version: int = STATE_VERSION

    def weight(self, topic: str, now: float) -> float:
        it = self.topics.get(topic)
        if it is None:
            return 0.0
        return it.weight * 0.5 ** ((now - it.last_updated) / self.half_life)

    def apply(self, o: Outcome) -> None:
        if o.disposition != "processed":
            return
        it = self.topics.setdefault(o.topic, Interest(last_updated=o.at))
        w = self.weight(o.topic, o.at) if o.topic in self.topics else 0.0
        gain = {"confirmed": self.gain_confirmed, "refuted": self.gain_refuted,
                "inconclusive": self.gain_inconclusive}[o.result]
        it.weight = max(0.0, w + gain)
        it.last_updated = o.at
        it.confirmed += o.result == "confirmed"
        it.refuted += o.result == "refuted"
        it.open_question = o.result == "confirmed" or (it.open_question and o.result != "refuted")
        self.updates += 1
        if len(self.topics) > self.max_topics:
            drop = min(self.topics, key=lambda t: (self.weight(t, o.at), t))
            del self.topics[drop]

    def open_questions(self, now: float, min_weight: float = 0.1) -> list[str]:
        return sorted(t for t, it in self.topics.items()
                      if it.open_question and self.weight(t, now) >= min_weight)

    # ---- persistence ----

    def to_dict(self) -> dict:
        d = asdict(self)
        d["topics"] = {k: asdict(v) for k, v in sorted(self.topics.items())}
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "InterestState":
        if d.get("version") != STATE_VERSION:
            raise ValueError(f"unsupported state version {d.get('version')}")
        topics = {k: Interest(**v) for k, v in d.get("topics", {}).items()}
        rest = {k: v for k, v in d.items() if k != "topics"}
        return cls(topics=topics, **rest)

    def save(self, path: str) -> None:
        """Atomic write: temp file in the same directory, fsync, rename."""
        d = os.path.dirname(os.path.abspath(path))
        fd, tmp = tempfile.mkstemp(prefix=".interest.", dir=d)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self.to_dict(), f, sort_keys=True)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    @classmethod
    def load(cls, path: str) -> "InterestState":
        with open(path, encoding="utf-8") as f:
            return cls.from_dict(json.load(f))
