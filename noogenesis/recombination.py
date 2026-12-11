"""Toy memory-recombination ablation (DMN-inspired exploration, ROADMAP P0).

A mock generator pairs one tag from each of two retrieved records and calls
the pair a "candidate". This measures only *structural* properties of the
retrieval modes:

- duplicate rate: candidate already explored (co-occurs in an existing
  record) or already generated earlier in the run;
- distant rate: the two tags come from different topics;
- relevance: the candidate touches a tag of an open question;
- distinct novel candidates produced.

It says nothing about whether any candidate is a good idea. A real
experiment needs a model generator and blinded review (see ROADMAP).
"""

from __future__ import annotations

import itertools
import random
from dataclasses import dataclass

from .memory import MemoryRecord, MemoryStore

MODES = ("query", "random", "associative")


@dataclass
class World:
    store: MemoryStore
    topic_of: dict[str, int]
    explored: set[tuple[str, str]]
    open_tags: frozenset[str]


def make_world(seed: int, n_topics: int = 6, tags_per_topic: int = 7,
               n_records: int = 120, n_open: int = 3,
               habituation: float = 0.5) -> World:
    rng = random.Random(seed)
    topics = [[f"t{k}_{j}" for j in range(tags_per_topic)] for k in range(n_topics)]
    topic_of = {t: k for k, ts in enumerate(topics) for t in ts}
    records, explored = [], set()
    for i in range(n_records):
        home = rng.randrange(n_topics)
        size = rng.randint(2, 4)
        tags = set(rng.sample(topics[home], size - 1))
        # mostly within-topic; occasionally one cross-topic tag
        pool = topics[rng.randrange(n_topics)] if rng.random() < 0.15 else topics[home]
        tags.add(rng.choice(pool))
        tags = frozenset(tags)
        records.append(MemoryRecord(f"m{i}", tags, created_at=float(i)))
        explored |= {tuple(sorted(p)) for p in itertools.combinations(tags, 2)}
    open_tags: set[str] = set()
    for q in range(n_open):
        t = frozenset(rng.sample(topics[rng.randrange(n_topics)], 2))
        records.append(MemoryRecord(f"q{q}", t, kind="open_question"))
        open_tags |= t
    return World(MemoryStore(records, habituation), topic_of, explored,
                 frozenset(open_tags))


@dataclass
class RecombinationResult:
    mode: str
    steps: int
    duplicates: int = 0
    novel: int = 0
    distant: int = 0
    relevant: int = 0
    empty: int = 0

    @property
    def duplicate_rate(self) -> float:
        made = self.steps - self.empty
        return self.duplicates / made if made else float("nan")


def run(world: World, mode: str, steps: int, seed: int) -> RecombinationResult:
    if mode not in MODES:
        raise ValueError(mode)
    rng = random.Random(seed)
    stimuli = sorted(world.store.records.values(), key=lambda r: r.id)
    res = RecombinationResult(mode, steps)
    generated: set[tuple[str, str]] = set()
    for _ in range(steps):
        stimulus = rng.choice(stimuli)                 # a new observation
        cues = world.open_tags | stimulus.tags
        if mode == "query":
            recs = world.store.query(cues, 2)
        elif mode == "random":
            recs = world.store.sample(2, rng)
        else:
            recs = world.store.associative(cues, 2, rng)
        if len(recs) < 2:
            res.empty += 1
            continue
        a = rng.choice(sorted(recs[0].tags))
        b = rng.choice(sorted(recs[1].tags - {a}) or sorted(recs[1].tags))
        if a == b:
            res.empty += 1
            continue
        cand = tuple(sorted((a, b)))
        if cand in world.explored or cand in generated:
            res.duplicates += 1
        else:
            res.novel += 1
        generated.add(cand)
        if world.topic_of[a] != world.topic_of[b]:
            res.distant += 1
        if set(cand) & world.open_tags:
            res.relevant += 1
    return res
