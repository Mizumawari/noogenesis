"""Bounded offline replay of changing attention. No model or host actions."""
from __future__ import annotations

import argparse
from collections import Counter
from copy import deepcopy
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
import random

from .events import Event
from .incubation import digest
from .memory import MemoryStore
from .salience import IgnitionScheduler, SalienceConfig
from .serendipity import (check_window, fixture, join_reviews, label, prepare, read,
                          revision, score, select_reviews)

ARMS = ("direct", "random", "associate", "diffuse", "wake", "drift",
        "alert_wide", "cycle", "shuffle", "fork", "midpoint", "delayed")
PANELS = {"full": ARMS, "core": ("random", "midpoint", "cycle", "shuffle"),
          "null": ("direct", "random", "random_b")}


@dataclass(frozen=True)
class State:
    arousal: float
    focus: float
    resolution: float
    breadth: float


# Sensitivity rises before resolution and narrowing. No outcome-trained parameters.
RAMP = (State(.1, .05, .05, 1), State(.5, .1, .2, .95),
        State(.9, .2, .45, .85), State(.95, .45, .7, .65),
        State(.95, .8, .95, .3))
WIDE = State(.95, .05, .05, 1)
STABLE = State(.6, .4, .5, .7)


def schedule(arm, slots, seed):
    if arm not in ARMS and arm != "random_b":
        raise ValueError("unknown arm")
    if arm in ("wake", "drift"):
        states = [RAMP[round(i * 4 / max(slots - 1, 1))] for i in range(slots)]
        return states if arm == "wake" else states[::-1]
    if arm in ("cycle", "shuffle", "fork", "delayed"):
        wave = RAMP + RAMP[-2:0:-1]
        states = [wave[i % len(wave)] for i in range(slots)]
        if arm == "delayed":
            # Rotate gain only, preserving the entire marginal, even for partial waves.
            states = [State(states[i-1].arousal, s.focus, s.resolution, s.breadth)
                      for i, s in enumerate(states)]
        if arm == "shuffle" and slots >= 4:
            # Condition on both endpoints and no identical consecutive states.
            rng = stream_for(seed, slots, "state-order")
            middle = states[1:-1]
            for _ in range(256):
                rng.shuffle(middle)
                candidate = states[:1] + middle + states[-1:]
                if candidate != states and all(a != b for a, b in zip(candidate, candidate[1:])):
                    return candidate
            # Short schedules may have no alternative; mark the contrast unavailable.
        return states
    return [{"diffuse": RAMP[0], "alert_wide": WIDE, "midpoint": RAMP[2]}.get(arm, STABLE)] * slots


def synthetic(seed):
    # Artificial common motifs across domains, never outcome labels.
    return [dict(row, motifs=sorted({"shape_" + t.split("_")[-1] for t in row["tags"]}))
            for row in fixture(seed)]


def layers(rows):
    if not isinstance(rows, list) or len(rows) > 256:
        raise ValueError("expected up to 256 records")
    coarse, canonical, base = {}, [], []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("expected a record")
        item = row.copy()
        motifs = item.pop("motifs", None)
        if not isinstance(motifs, list) or not 1 <= len(motifs) <= 8:
            raise ValueError("supply 1..8 abstract motifs per row")
        coarse[label(item.get("id"))] = sorted(set(map(label, motifs)))
        base.append(item)
    records, questions, domains, known = prepare(base)
    features = {}
    for r in records + questions:
        features[r.id] = (tuple(coarse[r.id]), (domains[r.id],), tuple(sorted(r.tags)))
        canonical.append((r.id, r.provenance, r.kind, features[r.id]))
    return records, questions, known, features, digest(canonical)


def propagate(records, features, old, state, q, stimulus, noise, background):
    """Use a synchronous, degree-normalized field. Never build the dense graph."""
    strengths = {}
    x = state.resolution
    weights = (1 - x, 2 * min(x, 1 - x), x)
    for level, weight in enumerate(weights):
        sums, degree = Counter(), Counter()
        for r in records:
            for tag in features[r.id][level]:
                sums[tag] += old.get(r.id, 0.)
                degree[tag] += 1
        goal = features[q.id][level]
        cue = features[stimulus.id][level]
        for r in records:
            value = old.get(r.id, 0.)
            keys = features[r.id][level]
            spread = sum((sums[t] - value) / max(1, degree[t] - 1) for t in keys)
            attention = sum(state.focus * (t in goal) + (1 - state.focus) *
                            (.75 * (t in cue) + .25 * background[level][t]) for t in keys)
            drive = (.45 * spread + .30 * attention) / len(keys)
            strengths[r.id] = strengths.get(r.id, 0.) + weight * drive / sum(weights)
    for r, jitter in zip(records, noise, strict=True):
        strengths[r.id] += .15 * old.get(r.id, 0.) + .10 * jitter
    keep = max(2, round(len(records) * state.breadth))
    active = sorted(strengths, key=lambda k: (-strengths[k], k))[:keep]
    return {k: strengths[k] for k in active}


def pick(records, field, rng):
    available = [r for r in records if r.id in field]
    pair = []
    for _ in range(2):
        r = rng.choices(available, weights=[field[v.id] ** 2 + 1e-12 for v in available])[0]
        available.remove(r)
        pair.append(r)
    return pair


def stream_for(seed, tick, name):
    return random.Random(f"{seed}/{tick}/{name}")


def question_stream(questions, slots, seed):
    """Shared across all arms; reshuffle every deck, independent of stimulus and state."""
    order = []
    rng = stream_for(seed, 0, "questions")
    while len(order) < slots:
        deck = list(questions)
        rng.shuffle(deck)
        if len(deck) == 8 and order:
            # A full wave per deck: reject repeating the same question at any phase.
            previous = order[-8:]
            for _ in range(128):
                if all(a.id != b.id for a, b in zip(previous, deck)):
                    break
                rng.shuffle(deck)
            else:
                deck = previous[1:] + previous[:1]
        order.extend(deck)
    return order[:slots]


def replay_arm(name, records, questions, known, features, stimuli, seed, block, capture, equalize):
    slots = len(stimuli)
    store = MemoryStore(records)
    gate = IgnitionScheduler(SalienceConfig(tau=3, threshold_on=1.1, threshold_off=.65,
                                            cooldown=2, quota=slots, quota_window=slots + 1))
    gates = {"main": gate}
    fields = {"main": {}}
    clocks = {"main": -1}
    order = question_stream(questions, slots, seed)
    background = []
    for level in range(3):
        counts = Counter(t for q in questions for t in features[q.id][level])
        background.append(Counter({k: count / len(questions) for k, count in counts.items()}))
    seen, paths, offers, pairs = set(known), set(), {}, {}
    trace, snapshot = [], None
    fork_at = None
    for tick, planned in enumerate(schedule(name, slots, seed)):
        lane, state = "main", planned
        if fork_at is not None:
            # Round-robin continuations consume ordinary slots, never extra ticks.
            lane = "wide" if (tick - fork_at) % 2 else "focused"
            state = WIDE if lane == "wide" else RAMP[-1]
        if equalize:
            state = State(.9, state.focus, state.resolution, state.breadth)
        clocks[lane] += 1
        local_tick = clocks[lane]
        gate = gates[lane]
        old = fields[lane]
        q = order[tick]
        stimulus = stimuli[tick]
        jitter = stream_for(seed, tick, "noise")
        field = propagate(records, features, old, state, q, stimulus,
                          [jitter.random() for _ in records], background)
        fields[lane] = field
        rng = stream_for(seed, tick, "null-pair" if name == "random_b" else "pair")
        cues = q.tags | stimulus.tags
        if name == "direct":
            pair = store.query(cues, 2)
        elif name in ("random", "random_b"):
            pair = store.sample(2, rng)
        elif name == "associate":
            pair = store.associative(cues, 2, rng)
        else:
            pair = pick(records, field, rng)
        step = dict(tick=tick, local_tick=local_tick, lane=lane, question=q.id, stimulus=stimulus.id,
                    state=asdict(state), active=len(field), decision="empty")
        trace.append(step)
        if len(pair) < 2:
            continue
        left, right = pair
        a = rng.choice(sorted(left.tags))
        if not right.tags - {a}:
            continue
        tags = tuple(sorted((a, rng.choice(sorted(right.tags - {a})))))
        path = tuple(sorted((left.id, right.id)))
        if tags in seen or path in paths:
            step["decision"] = "duplicate"
            continue
        seen.add(tags)
        paths.add(path)
        peak = sum(field.get(i, 0.) for i in path) / 2
        rise = sum(max(0., field.get(i, 0.) - old.get(i, 0.)) for i in path) / 2
        signal = state.arousal * (1 + peak + rise)
        event = Event(str(tick), "transition", local_tick, "link", q.id)
        fired = gate.feed(event, memory_reactivation=signal)
        key = digest([block, tags])
        step.update(decision=gate.last_decision, candidate=key, records=path, peak=peak,
                    rise=rise, signal=signal, activation=gate.activation(q.id, local_tick))
        if fired:
            step["snapshot"] = digest([block, name, tick, field, step])
            if capture == (name, tick):
                # Delay interpretation. Retain just the evidence needed to
                # recognize an unseen bridge under a subsequent snapshot.
                snapshot = dict(arm=name, before=old, after=field, trace=trace[-3:],
                                fingerprint=step["snapshot"], interpretation=None,
                                tags=tags, motifs=[features[k][0] for k in path],
                                observed=sorted({digest(features[r.id][2]) for r in records}))
            if name == "fork" and fork_at is None and slots - tick >= 3:
                fork_at = tick
                clocks = {"wide": local_tick, "focused": local_tick}
                fields = {"wide": field.copy(), "focused": field.copy()}
                gates = {"wide": deepcopy(gate), "focused": deepcopy(gate)}
        offers[key] = dict(tick=tick, gate=gate.last_decision, records=path)
        pairs[key] = tags
    return dict(offers=offers, trace=trace, fork_at=fork_at), pairs, snapshot


def run(rows, *, total, percent=0, seed=0, cap=2, seconds=300, capture=None,
        panel="full", equalize=False, used=0):
    for value, low, high in ((total, 0, 100000), (percent, 0, 5), (cap, 1, 10), (seconds, 1, 3600)):
        if type(value) is not int or not low <= value <= high:
            raise ValueError("invalid budget")
    if type(seed) is not int:
        raise ValueError("invalid seed")
    check_window(total, percent, used)
    if panel not in PANELS or type(equalize) is not bool:
        raise ValueError("invalid panel or sensitivity")
    arms = PANELS[panel]
    slots = min(16, total * percent // (100 * len(arms)))
    report = dict(experiment="transition-v2", seed=seed, slots_per_arm=slots,
                  panel=panel, equalize=equalize,
                  reserved=slots * len(arms), seconds=seconds, cap=cap, arms={}, review=[])
    if not slots:
        return report
    records, questions, known, features, corpus = layers(rows)
    source = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    block = digest([revision(), source, corpus, seed, total, percent, cap, seconds, panel, equalize])
    report.update(block=block, corpus=corpus)
    stimuli = random.Random(seed).choices(records, k=slots)
    pool = {}
    report["order_contrast"] = (panel != "null" and
                                schedule("cycle", slots, seed) != schedule("shuffle", slots, seed))
    for name in arms:
        arm, pairs, snapshot = replay_arm(name, records, questions, known, features, stimuli,
                                          seed, block, capture, equalize)
        if snapshot:
            report["capture"] = snapshot
        arm["selected"] = select_reviews(arm["offers"], cap, seed, name)
        for keys in arm["selected"].values():
            for k in keys:
                pool[k] = pairs[k]
        report["arms"][name] = arm
    if capture and "capture" not in report:
        raise ValueError("no ignition at that arm and tick")
    report["review"] = [dict(id=k, tags=pool[k]) for k in sorted(pool)]
    return report


def revisit_capture(snapshot, rows):
    """Read-only cue check. A repeated memory alone cannot wake an idea."""
    records, _, _, features, _ = layers(rows)
    tags, motifs, observed = (snapshot[k] for k in ("tags", "motifs", "observed"))
    if (not isinstance(tags, (tuple, list)) or len(tags) != 2 or
            not isinstance(motifs, (tuple, list)) or len(motifs) != 2 or
            not isinstance(observed, list) or len(observed) > 256):
        raise ValueError("invalid capture")
    if any(not isinstance(part, (tuple, list)) or not 1 <= len(part) <= 8 for part in motifs):
        raise ValueError("invalid motifs")
    left, right = [set(map(label, part)) for part in motifs]
    unique_left, unique_right = left - right, right - left
    pair = set(map(label, tags))
    seen = set(map(label, observed))
    links = []
    for r in records:
        abstract, _, fine = features[r.id]
        if digest(fine) in seen:
            continue
        if pair <= r.tags or (unique_left.intersection(abstract) and unique_right.intersection(abstract)):
            links.append(r.id)
            seen.add(digest(fine))
    return dict(fingerprint=label(snapshot["fingerprint"]), new_bridges=links,
                interpretation=None, advisory_only=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--total", type=int, required=True)
    parser.add_argument("--percent", type=int, default=0)
    parser.add_argument("--used", type=int, help="previous attempts in this window")
    parser.add_argument("--panel", choices=PANELS, default="core")
    parser.add_argument("--equalize", action="store_true")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--cap", type=int, default=2)
    parser.add_argument("--seconds", type=int, default=300)
    parser.add_argument("--records", type=Path)
    view = parser.add_mutually_exclusive_group()
    view.add_argument("--blind", action="store_true")
    view.add_argument("--capture", nargs=2, metavar=("ARM", "TICK"))
    view.add_argument("--outcomes", type=Path)
    view.add_argument("--revisit", type=Path)
    parser.add_argument("--expectations", type=Path)
    args = parser.parse_args()
    try:
        if bool(args.outcomes) != bool(args.expectations):
            raise ValueError("provide both expectations and outcomes")
        if args.revisit:
            if not args.records:
                raise ValueError("provide an updated --records snapshot")
            # Compare existing artifacts only. No generator, reservation or slot.
            result = revisit_capture(read(args.revisit), read(args.records))
            print(json.dumps(dict(result, reserved=0), sort_keys=True))
            return
        if args.used is None:
            if args.percent:
                raise ValueError("declare --used for this shared window")
            args.used = 0
        check_window(args.total, args.percent, args.used)
        rows = []
        if 0 < args.percent <= 5 and 0 <= args.total <= 100000 and args.total * args.percent >= 100 * len(PANELS[args.panel]):
            rows = read(args.records) if args.records else synthetic(args.seed)
        if args.capture and not rows:
            raise ValueError("nonzero budget required for capture")
        capture = (args.capture[0], int(args.capture[1])) if args.capture else None
        result = run(rows, total=args.total, percent=args.percent, seed=args.seed,
                     cap=args.cap, seconds=args.seconds, capture=capture,
                     panel=args.panel, equalize=args.equalize, used=args.used)
        if args.blind:
            result = result["review"]
        elif args.capture:
            result = result["capture"]
        elif args.outcomes:
            result = score(result, join_reviews(read(args.expectations), read(args.outcomes)))
        print(json.dumps(result, sort_keys=True, ensure_ascii=False))
    except (ValueError, OSError, TypeError, KeyError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
