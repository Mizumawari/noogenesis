"""Minimal persistent feedback-loop experiment (issue #5, next milestone).

Question: does an outcome-updated, persisted interest state improve which
stimuli a budget-limited processor examines later, beyond a fixed rule and
beyond exploration without memory? And does it *hurt* when the world
changes, so that remembered interests are stale?

Design (pre-declared; all parameters below were fixed before running):

- World: 30 topics. Each session (20 steps) a set of 5 topics is
  "fruitful": its stimuli are important with probability 0.35, versus 0.03
  elsewhere. In the **stationary** world the fruitful set never changes; in
  the **shifting** control it is redrawn every session.
- Each step 15 stimuli arrive; the processor may examine 3. Magnitude is
  only weakly informative of importance.
- The processor is a mock (no model): an important stimulus is confirmed
  with probability 0.9 (else inconclusive); an unimportant one is refuted
  with probability 0.8 (else inconclusive).
- Policies, same stimuli and same budget:
    A  rule: highest magnitude;
    B  rule plus one random exploration slot (no memory);
    C  B plus a persistent interest state updated from outcomes and used in
       scoring; saved to disk and reloaded at every session boundary
       (a restart);
    D  C with the state reset at every session boundary (reset control).
- Metrics: recall and precision of important stimuli examined, both over
  all sessions and over the second half; in the shifting world, budget spent
  on topics that were fruitful last session but no longer are.

Caveat: the same author wrote the world and the policies. The stationary
world is built so that memory can help; the informative comparisons are C
versus D (does persistence matter?) and stationary versus shifting (does
persistence cost anything when the world changes?).
"""

from __future__ import annotations

import os
import random
import statistics
import tempfile
from dataclasses import dataclass

from .interest import InterestState, Outcome

TOPICS = 30
FRUITFUL = 5
SESSIONS = 10
STEPS = 20
PER_STEP = 15
BUDGET = 3
P_IMPORTANT = (0.35, 0.03)
INTEREST_WEIGHT = 1.0
HALF_LIFE = 40.0
POLICIES = ("A_rule", "B_explore", "C_persistent", "D_reset")


@dataclass(frozen=True)
class Stimulus:
    id: str
    step: int
    topic: str
    magnitude: float
    important: bool


def make_world(seed: int, shifting: bool) -> tuple[list[list[Stimulus]], list[set[str]]]:
    rng = random.Random(seed)
    topics = [f"t{i:02d}" for i in range(TOPICS)]
    fruitful_by_session: list[set[str]] = []
    fruitful = set(rng.sample(topics, FRUITFUL))
    steps: list[list[Stimulus]] = []
    n = 0
    for s in range(SESSIONS):
        if shifting and s > 0:
            fruitful = set(rng.sample(topics, FRUITFUL))
        fruitful_by_session.append(set(fruitful))
        for k in range(STEPS):
            step = s * STEPS + k
            batch = []
            for _ in range(PER_STEP):
                n += 1
                t = rng.choice(topics)
                imp = rng.random() < (P_IMPORTANT[0] if t in fruitful else P_IMPORTANT[1])
                mag = max(0.0, 1.0 + 0.4 * imp + rng.gauss(0, 0.5))
                batch.append(Stimulus(f"s{n}", step, t, mag, imp))
            steps.append(batch)
    return steps, fruitful_by_session


def mock_process(st: Stimulus, rng: random.Random) -> str:
    if st.important:
        return "confirmed" if rng.random() < 0.9 else "inconclusive"
    return "refuted" if rng.random() < 0.8 else "inconclusive"


@dataclass
class RunResult:
    policy: str
    examined: int = 0
    hits: int = 0
    important: int = 0
    hits_late: int = 0
    important_late: int = 0
    examined_late: int = 0
    stale_budget: int = 0       # shifting world: examined topics fruitful last session only
    restarts: int = 0

    @property
    def recall(self) -> float:
        return self.hits / self.important if self.important else 0.0

    @property
    def precision(self) -> float:
        return self.hits / self.examined if self.examined else 0.0

    @property
    def recall_late(self) -> float:
        return self.hits_late / self.important_late if self.important_late else 0.0


def run_policy(policy: str, seed: int, shifting: bool, state_dir: str | None = None,
               persist_to_disk: bool = True) -> RunResult:
    if policy not in POLICIES:
        raise ValueError(policy)
    steps, fruitful_by_session = make_world(seed, shifting)
    explore_rng = random.Random(seed * 7919 + 1)   # identical across B, C, D
    proc_rng = random.Random(seed * 104729 + 2)
    res = RunResult(policy)
    state = InterestState("agent", half_life=HALF_LIFE)
    path = os.path.join(state_dir, f"{policy}-{seed}.json") if state_dir else None
    for i, batch in enumerate(steps):
        session, now = i // STEPS, float(i)
        if i % STEPS == 0 and i > 0:
            if policy == "D_reset":
                state = InterestState("agent", half_life=HALF_LIFE)
            elif policy == "C_persistent" and persist_to_disk and path:
                state.save(path)                       # stop ...
                state = InterestState.load(path)       # ... and resume
                res.restarts += 1
        late = session >= SESSIONS // 2
        res.important += sum(s.important for s in batch)
        if late:
            res.important_late += sum(s.important for s in batch)
        if policy == "A_rule":
            chosen = sorted(batch, key=lambda s: (-s.magnitude, s.id))[:BUDGET]
        else:
            use_interest = policy in ("C_persistent", "D_reset")
            score = (lambda s: s.magnitude + INTEREST_WEIGHT * state.weight(s.topic, now)) \
                if use_interest else (lambda s: s.magnitude)
            ranked = sorted(batch, key=lambda s: (-score(s), s.id))
            chosen = ranked[:BUDGET - 1]
            rest = ranked[BUDGET - 1:]
            chosen.append(rest[explore_rng.randrange(len(rest))])
        for st in chosen:
            result = mock_process(st, proc_rng)
            res.examined += 1
            res.hits += st.important
            if late:
                res.examined_late += 1
                res.hits_late += st.important
            if shifting and session > 0 and st.topic in fruitful_by_session[session - 1] \
                    and st.topic not in fruitful_by_session[session]:
                res.stale_budget += 1
            state.apply(Outcome(origin=("world", st.id), topic=st.topic, at=now,
                                disposition="processed", result=result,
                                info_predicted=0.0, info_observed=float(result == "confirmed")))
    return res


def run(seeds: int = 20) -> dict:
    out: dict = {"seeds": seeds, "parameters": {
        "topics": TOPICS, "fruitful": FRUITFUL, "sessions": SESSIONS, "steps": STEPS,
        "per_step": PER_STEP, "budget": BUDGET, "p_important": P_IMPORTANT,
        "interest_weight": INTEREST_WEIGHT, "half_life": HALF_LIFE}}
    with tempfile.TemporaryDirectory() as d:
        for world, shifting in (("stationary", False), ("shifting", True)):
            rows = {}
            for p in POLICIES:
                rs = [run_policy(p, s, shifting, d) for s in range(seeds)]

                def ms(xs):
                    return [round(statistics.fmean(xs), 3), round(statistics.pstdev(xs), 3)]
                rows[p] = {"recall": ms([r.recall for r in rs]),
                           "precision": ms([r.precision for r in rs]),
                           "recall_late": ms([r.recall_late for r in rs]),
                           "stale_budget_share": ms([r.stale_budget / r.examined for r in rs]),
                           "restarts": rs[0].restarts}
            out[world] = rows
    return out
