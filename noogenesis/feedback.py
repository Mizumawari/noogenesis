"""Minimal persistent feedback-loop experiment (issue #5), v2.

Question: does an outcome-updated interest state that survives restarts
improve which stimuli a budget-limited processor examines, compared with a
fixed rule, exploration without memory, and simple adaptive baselines? And
what does it cost when the world changes?

All parameters below are declared before the reported runs. Development
used seeds 0-19 on the ``stationary`` and ``shifting`` worlds (first PR
round). The reported runs use seeds 1000-1019; the ``gradual``,
``recurring`` and ``noisy`` worlds and the F/G baselines and the drift
guard were added after the first round and run once with these values.
Nothing was tuned on the reported seeds.

World: 30 topics, 10 sessions x 20 steps, 15 stimuli per step, budget 3.
A topic is fruitful (P(important) 0.35) or not (0.03).

- stationary: fruitful set fixed
- shifting: fruitful set redrawn every session (abrupt drift)
- gradual: one fruitful topic swapped out per session
- recurring: set R1, except sessions 3 and 7 use a disjoint set R2
- noisy: stationary set; 20% of verified results flipped, 10% of outcomes
  lost, the rest delivered 0-10 steps late
- censored (second review round): stationary set; outcomes delivered 0-30
  steps late and lost (censored) if they would arrive after the end of the
  session (20 steps), so long delays are mostly lost rather than late.
- costly (second review round): stationary set; each stimulus costs 1-3
  units, budget 6 units per step, filled greedily in score order

Outcomes are keyed per stimulus: the processor's result, loss and delay
for a stimulus depend only on (seed, stimulus id), so every policy that
examines a stimulus sees the same outcome.

Policies (same stimuli, same budget):

- A_rule: highest magnitude
- B_explore: A with one of three slots chosen at random (no memory)
- C_persistent: B plus interest weight in the score; state committed and
  reloaded at each session boundary
- C_noexplore: C without the random slot
- C_guard: C plus drift guard (3 consecutive refutations reset a topic)
- F_window: B plus a recent-window hit rate per topic (last 10 verified
  results), bonus 2 x rate
- G_dUCB: discounted UCB per topic (gamma 0.98 per step, bonus
  2 x (mean + 0.5/sqrt(n+1))), no random slot
- D_reset_oracle: C with the state reset at every session boundary. This
  is a control, not a deployable policy: it is told when the world may
  change.

Caveat: the same author wrote the worlds and the policies. Restart here is
serialization equivalence (state written, discarded and re-read inside one
process); the real process-crash path is tested separately in
``tests/test_interest.py``.
"""

from __future__ import annotations

import hashlib
import math
import os
import random
import statistics
import tempfile
from collections import defaultdict, deque
from dataclasses import dataclass

from .interest import Config, InterestState, Outcome, StateStore

TOPICS = 30
FRUITFUL = 5
SESSIONS = 10
STEPS = 20
PER_STEP = 15
BUDGET = 3
P_IMPORTANT = (0.35, 0.03)
INTEREST_WEIGHT = 1.0
HALF_LIFE = 40.0
DRIFT_REFUTES = 3
BASELINE_SCALE = 2.0
WINDOW = 10
GAMMA = 0.98
NOISE_FLIP, NOISE_LOSS, NOISE_DELAY = 0.2, 0.1, 10
REORDER_WINDOW = 20.0
REPORT_SEEDS = range(1000, 1020)
WORLDS = ("stationary", "shifting", "gradual", "recurring", "noisy", "censored", "costly")
HELD_OUT = ("gradual", "recurring", "noisy", "censored", "costly")
COST_BUDGET = 6
CENSOR_DELAY = 30
POLICIES = ("A_rule", "B_explore", "C_persistent", "C_noexplore", "C_guard",
            "F_window", "G_dUCB", "D_reset_oracle")
INTEREST_POLICIES = ("C_persistent", "C_noexplore", "C_guard", "D_reset_oracle")


@dataclass(frozen=True)
class Stimulus:
    id: str
    step: int
    topic: str
    magnitude: float
    important: bool


def make_world(seed: int, kind: str) -> tuple[list[list[Stimulus]], list[set[str]]]:
    if kind not in WORLDS:
        raise ValueError(kind)
    rng = random.Random(seed)
    topics = [f"t{i:02d}" for i in range(TOPICS)]
    fruitful = set(rng.sample(topics, FRUITFUL))
    r2 = set(rng.sample(sorted(set(topics) - fruitful), FRUITFUL))
    by_session: list[set[str]] = []
    steps: list[list[Stimulus]] = []
    n = 0
    for s in range(SESSIONS):
        if kind == "shifting" and s > 0:
            fruitful = set(rng.sample(topics, FRUITFUL))
        elif kind == "gradual" and s > 0:
            out = rng.choice(sorted(fruitful))
            fruitful = (fruitful - {out}) | {rng.choice(sorted(set(topics) - fruitful))}
        current = r2 if (kind == "recurring" and s in (3, 7)) else fruitful
        by_session.append(set(current))
        for k in range(STEPS):
            step = s * STEPS + k
            batch = []
            for _ in range(PER_STEP):
                n += 1
                t = rng.choice(topics)
                imp = rng.random() < (P_IMPORTANT[0] if t in current else P_IMPORTANT[1])
                mag = max(0.0, 1.0 + 0.4 * imp + rng.gauss(0, 0.5))
                batch.append(Stimulus(f"s{n}", step, t, mag, imp))
            steps.append(batch)
    return steps, by_session


def stimulus_cost(seed: int, st: Stimulus, kind: str) -> int:
    if kind != "costly":
        return 1
    h = hashlib.sha256(f"cost:{seed}:{st.id}".encode()).digest()
    return 1 + h[0] % 3


def keyed_outcome(seed: int, st: Stimulus, kind: str) -> tuple[str, bool, int]:
    """(result, lost, delay) for a stimulus; identical for every policy."""
    h = hashlib.sha256(f"{seed}:{st.id}".encode()).digest()
    rng = random.Random(int.from_bytes(h[:8], "big"))
    if st.important:
        result = "confirmed" if rng.random() < 0.9 else "inconclusive"
    else:
        result = "refuted" if rng.random() < 0.8 else "inconclusive"
    flip, lost, delay = rng.random(), rng.random(), rng.randrange(NOISE_DELAY + 1)
    if kind == "censored":
        return result, False, rng.randrange(CENSOR_DELAY + 1)
    if kind != "noisy":
        return result, False, 0
    if result != "inconclusive" and flip < NOISE_FLIP:
        result = "refuted" if result == "confirmed" else "confirmed"
    return result, lost < NOISE_LOSS, delay


def interest_config(guard: bool) -> Config:
    return Config(half_life=HALF_LIFE, reorder_window=REORDER_WINDOW, replay_horizon=400.0,
                  drift_refutes=DRIFT_REFUTES if guard else 0, trusted_reporters=("mock",))


class _Window:
    def __init__(self) -> None:
        self.h: dict[str, deque] = defaultdict(lambda: deque(maxlen=WINDOW))

    def bonus(self, topic: str, now: float) -> float:
        d = self.h.get(topic)
        return BASELINE_SCALE * (sum(d) / len(d)) if d else 0.0

    def update(self, topic: str, result: str, at: float) -> None:
        if result != "inconclusive":
            self.h[topic].append(result == "confirmed")


class _DUCB:
    def __init__(self) -> None:
        self.n: dict[str, float] = {}
        self.s: dict[str, float] = {}
        self.t: dict[str, float] = {}

    def _decayed(self, topic: str, now: float) -> tuple[float, float]:
        if topic not in self.n:
            return 0.0, 0.0
        f = GAMMA ** max(0.0, now - self.t[topic])
        return self.n[topic] * f, self.s[topic] * f

    def bonus(self, topic: str, now: float) -> float:
        n, s = self._decayed(topic, now)
        mean = s / n if n > 0 else 0.0
        return BASELINE_SCALE * (mean + 0.5 / math.sqrt(n + 1))

    def update(self, topic: str, result: str, at: float) -> None:
        if result == "inconclusive":
            return
        now = max(at, self.t.get(topic, at))
        n, s = self._decayed(topic, now)
        self.n[topic], self.s[topic], self.t[topic] = n + 1, s + (result == "confirmed"), now


@dataclass
class RunResult:
    policy: str
    examined: int = 0
    hits: int = 0
    important: int = 0
    stale_budget: int = 0
    restarts: int = 0
    drift_resets: int = 0
    quarantined: int = 0

    @property
    def recall(self) -> float:
        return self.hits / self.important if self.important else 0.0

    @property
    def precision(self) -> float:
        return self.hits / self.examined if self.examined else 0.0

    @property
    def stale_share(self) -> float:
        return self.stale_budget / self.examined if self.examined else 0.0


def run_policy(policy: str, seed: int, kind: str, state_dir: str | None = None) -> RunResult:
    if policy not in POLICIES:
        raise ValueError(policy)
    steps, by_session = make_world(seed, kind)
    explore_rng = random.Random(seed * 7919 + 1)
    res = RunResult(policy)
    cfg = interest_config(policy == "C_guard")
    state = InterestState("agent", cfg) if policy in INTEREST_POLICIES else None
    model = _Window() if policy == "F_window" else _DUCB() if policy == "G_dUCB" else None
    path = os.path.join(state_dir, f"{policy}-{kind}-{seed}.json") if state_dir else None
    pending: dict[int, list[tuple[Stimulus, str]]] = defaultdict(list)
    explore = policy in ("B_explore", "C_persistent", "C_guard", "F_window", "D_reset_oracle")

    def bonus(s: Stimulus, now: float) -> float:
        if state is not None:
            return INTEREST_WEIGHT * state.weight(s.topic, now)
        if model is not None:
            return model.bonus(s.topic, now)
        return 0.0

    for i, batch in enumerate(steps):
        session, now = i // STEPS, float(i)
        if i % STEPS == 0 and i > 0:
            if policy == "D_reset_oracle":
                state = InterestState("agent", cfg)
            elif state is not None and path:
                with StateStore(path, "agent", cfg) as store:
                    store.commit(state)
                    state = store.load()
                res.restarts += 1
        res.important += sum(s.important for s in batch)
        ranked = sorted(batch, key=lambda s: (-(s.magnitude + bonus(s, now)), s.id))
        budget = COST_BUDGET if kind == "costly" else BUDGET
        cost = {s.id: stimulus_cost(seed, s, kind) for s in batch}
        chosen, used = [], 0
        for s in ranked:
            if used + cost[s.id] <= budget - (1 if explore else 0):
                chosen.append(s)
                used += cost[s.id]
            if used >= budget - (1 if explore else 0):
                break
        if explore:
            rest = [s for s in ranked if s not in chosen and cost[s.id] <= budget - used]
            if rest:
                chosen.append(rest[explore_rng.randrange(len(rest))])
        prev = by_session[session - 1] if session > 0 else by_session[0]
        for st in chosen:
            res.examined += 1
            res.hits += st.important
            if st.topic in prev and st.topic not in by_session[session]:
                res.stale_budget += 1
            result, lost, delay = keyed_outcome(seed, st, kind)
            if kind == "censored" and (i + delay) // STEPS != session:
                lost = True
            if not lost:
                pending[i + delay].append((st, result))
        for st, result in pending.pop(i, []):   # delivered at end of step
            if state is not None:
                verdict = state.apply(Outcome(
                    origin=("world", st.id), topic=st.topic, at=float(st.step),
                    disposition="processed", result=result, reporter="mock",
                    evidence_ref=f"mock:{st.id}"))
                res.quarantined += verdict.startswith("quarantined")
            elif model is not None:
                model.update(st.topic, result, float(st.step))
    if state is not None:
        res.drift_resets = state.counts.get("drift_reset", 0)
    return res


def _paired_ci(diffs: list[float], seed: int = 0, n: int = 2000) -> list[float]:
    rng = random.Random(seed)
    means = sorted(statistics.fmean(rng.choices(diffs, k=len(diffs))) for _ in range(n))
    return [round(statistics.fmean(diffs), 3), round(means[int(0.025 * n)], 3),
            round(means[int(0.975 * n) - 1], 3)]


def run(seeds=REPORT_SEEDS) -> dict:
    seeds = list(seeds) if not isinstance(seeds, int) else list(range(1000, 1000 + seeds))
    out: dict = {"seeds": [seeds[0], seeds[-1]], "held_out_worlds": list(HELD_OUT), "parameters": {
        "topics": TOPICS, "fruitful": FRUITFUL, "sessions": SESSIONS, "steps": STEPS,
        "per_step": PER_STEP, "budget": BUDGET, "p_important": P_IMPORTANT,
        "interest_weight": INTEREST_WEIGHT, "half_life": HALF_LIFE,
        "drift_refutes": DRIFT_REFUTES, "baseline_scale": BASELINE_SCALE,
        "window": WINDOW, "gamma": GAMMA, "noise": [NOISE_FLIP, NOISE_LOSS, NOISE_DELAY]}}
    with tempfile.TemporaryDirectory() as d:
        for kind in WORLDS:
            runs = {p: [run_policy(p, s, kind, d) for s in seeds] for p in POLICIES}
            rows = {}
            for p, rs in runs.items():
                rows[p] = {
                    "recall": [round(statistics.fmean(r.recall for r in rs), 3),
                               round(statistics.pstdev(r.recall for r in rs), 3)],
                    "precision": round(statistics.fmean(r.precision for r in rs), 3),
                    "stale_share": round(statistics.fmean(r.stale_share for r in rs), 3),
                    "recall_minus_A": _paired_ci([r.recall - a.recall for r, a in zip(rs, runs["A_rule"])]),
                }
            g, c = runs["C_guard"], runs["C_persistent"]
            ne, u = runs["C_noexplore"], runs["G_dUCB"]
            out[kind] = {"policies": rows,
                         "C_guard_minus_C_recall": _paired_ci([x.recall - y.recall for x, y in zip(g, c)]),
                         "C_noexplore_minus_G_recall": _paired_ci([x.recall - y.recall for x, y in zip(ne, u)]),
                         "C_guard_drift_resets": round(statistics.fmean(r.drift_resets for r in g), 1),
                         "quarantined_C": round(statistics.fmean(r.quarantined for r in c), 1)}
    return out
