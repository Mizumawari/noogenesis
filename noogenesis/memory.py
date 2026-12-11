"""Memory records, retrieval modes and a bounded expiring candidate queue.

Retrieval modes compared in the recombination ablation (ROADMAP P0):

- ``query``: rank by tag overlap with an explicit query (conventional RAG).
- ``random``: uniform sampling (control for "any recombination helps").
- ``associative``: spreading activation from recent stimuli and open
  questions, with habituation so the same records are not reactivated
  over and over.
"""

from __future__ import annotations

import heapq
import itertools
import random
from dataclasses import dataclass, field


@dataclass(frozen=True)
class MemoryRecord:
    id: str
    tags: frozenset[str]
    created_at: float = 0.0
    kind: str = "episodic"            # episodic | semantic | open_question
    provenance: str = ""


def jaccard(a: frozenset[str], b: frozenset[str]) -> float:
    return len(a & b) / len(a | b) if a or b else 0.0


class MemoryStore:
    def __init__(self, records: list[MemoryRecord] | None = None,
                 habituation: float = 0.5) -> None:
        if not 0.0 <= habituation < 1.0:
            raise ValueError("habituation must be in [0, 1)")
        self.records: dict[str, MemoryRecord] = {}
        self.habituation = habituation
        self._uses: dict[str, int] = {}
        for r in records or []:
            self.add(r)

    def add(self, record: MemoryRecord) -> None:
        if record.id in self.records:
            raise ValueError(f"duplicate memory id: {record.id}")
        self.records[record.id] = record

    def _ordered(self) -> list[MemoryRecord]:
        return [self.records[k] for k in sorted(self.records)]

    def query(self, tags: frozenset[str], k: int) -> list[MemoryRecord]:
        ranked = sorted(self._ordered(), key=lambda r: (-jaccard(r.tags, tags), r.id))
        return [r for r in ranked if jaccard(r.tags, tags) > 0][:k]

    def sample(self, k: int, rng: random.Random) -> list[MemoryRecord]:
        recs = self._ordered()
        return rng.sample(recs, min(k, len(recs)))

    def associative(self, cues: frozenset[str], k: int, rng: random.Random,
                    hops: int = 2) -> list[MemoryRecord]:
        """Spread activation from cue tags through shared tags.

        Records directly matching the cues get weight 1, records reached
        through one shared tag of those get a decayed weight, and so on.
        Each use multiplies a record's weight by (1 - habituation)^uses.
        Sampling is weighted (not argmax) so exploration continues.
        """
        weight: dict[str, float] = {}
        frontier, seen_tags, w = set(cues), set(cues), 1.0
        for _ in range(hops):
            reached = [r for r in self._ordered() if r.tags & frontier]
            nxt: set[str] = set()
            for r in reached:
                weight[r.id] = weight.get(r.id, 0.0) + w * len(r.tags & frontier)
                nxt |= r.tags
            frontier = nxt - seen_tags
            seen_tags |= nxt
            w *= 0.5
            if not frontier:
                break
        for rid in weight:
            weight[rid] *= (1.0 - self.habituation) ** self._uses.get(rid, 0)
        chosen: list[MemoryRecord] = []
        pool = {rid: wt for rid, wt in weight.items() if wt > 0}
        while pool and len(chosen) < k:
            ids = sorted(pool)
            pick = rng.choices(ids, weights=[pool[i] for i in ids])[0]
            chosen.append(self.records[pick])
            del pool[pick]
        for r in chosen:
            self._uses[r.id] = self._uses.get(r.id, 0) + 1
        return chosen


@dataclass(order=True)
class _Item:
    neg_priority: float
    seq: int
    expires_at: float = field(compare=False)
    payload: object = field(compare=False)


class BoundedQueue:
    """Priority queue with a hard capacity and per-item expiry.

    When full, a new item only enters if it outranks the lowest-priority
    item, which is then evicted. Expired items are dropped on access.
    Prevents self-generated candidates from accumulating without bound.
    """

    def __init__(self, capacity: int, ttl: float) -> None:
        if capacity <= 0 or ttl <= 0:
            raise ValueError("capacity and ttl must be positive")
        self.capacity, self.ttl = capacity, ttl
        self._items: list[_Item] = []
        self._seq = itertools.count()
        self.evicted = 0
        self.expired = 0
        self.rejected = 0

    def __len__(self) -> int:
        return len(self._items)

    def _purge(self, now: float) -> None:
        keep = [i for i in self._items if i.expires_at > now]
        self.expired += len(self._items) - len(keep)
        self._items = keep
        heapq.heapify(self._items)

    def push(self, payload: object, priority: float, now: float) -> bool:
        self._purge(now)
        item = _Item(-priority, next(self._seq), now + self.ttl, payload)
        if len(self._items) < self.capacity:
            heapq.heappush(self._items, item)
            return True
        worst = max(self._items)            # lowest priority, newest on ties
        if item < worst:
            self._items.remove(worst)
            heapq.heapify(self._items)
            heapq.heappush(self._items, item)
            self.evicted += 1
            return True
        self.rejected += 1
        return False

    def pop(self, now: float) -> object | None:
        self._purge(now)
        return heapq.heappop(self._items).payload if self._items else None
