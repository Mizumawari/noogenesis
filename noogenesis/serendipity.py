"""Optional, offline background exploration experiment for issue #5."""
from __future__ import annotations

import argparse
import hashlib
import itertools
import json
from pathlib import Path
import random
import re

from .events import Event
from .incubation import compare_applications, digest, dream_matches, revisit
from .memory import MemoryRecord, MemoryStore
from .recombination import make_world
from .salience import IgnitionScheduler, SalienceConfig

ARMS = ("direct", "random", "associate", "persist", "exchange")


def revision():
    names = ("serendipity", "incubation", "memory", "salience", "events", "recombination")
    return digest([hashlib.sha256(Path(__file__).with_name(name + ".py").read_bytes()).hexdigest()
                   for name in names])


def label(value):
    if not isinstance(value, str) or not re.fullmatch(r"[\w.:/-]{1,80}", value):
        raise ValueError("expected an opaque identifier")
    return value


def fixture(seed):
    world = make_world(seed)
    return [dict(id=r.id, tags=sorted(r.tags), question=r.kind == "open_question",
                 origin=f"pool{i % 3}", domain=str(world.topic_of[min(r.tags)]))
            for i, r in enumerate(world.store.records.values())]


def prepare(rows):
    if not isinstance(rows, list) or not 2 <= len(rows) <= 512:
        raise ValueError("expected 2..512 rows")
    records, domains, known = [], {}, set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"id", "origin", "tags", "domain", "question"}:
            raise ValueError("invalid record fields")
        tags = row["tags"]
        if not isinstance(tags, list) or not 1 <= len(tags) <= 16 or type(row["question"]) is not bool:
            raise ValueError("invalid tags or question flag")
        rid = label(row["id"])
        if rid in domains:
            raise ValueError("duplicate record")
        domains[rid] = label(row["domain"])
        keys = frozenset(map(label, tags))
        known.update(itertools.combinations(sorted(keys), 2))
        kind = "open_question" if row["question"] else "episodic"
        records.append(MemoryRecord(rid, keys, kind=kind, provenance=label(row["origin"])))
    records.sort(key=lambda r: r.id)
    questions = [r for r in records if r.kind == "open_question"]
    if not questions:
        raise ValueError("provide an open question for the direct control")
    memories = [r for r in records if r.kind != "open_question"]
    if len(memories) < 2:
        raise ValueError("provide at least two memories")
    return memories, questions, domains, known


def check_window(total, percent, used):
    """Reject a second block on host-declared usage. No private state or daemon."""
    if type(used) is not int or not 0 <= used <= total:
        raise ValueError("invalid previous usage")
    if percent and used:
        raise ValueError("shared exploration window already used")


def select_reviews(offers, cap, seed, arm):
    """One random permutation, three nested views, at most 2K unique reviews."""
    # Shared random ranks pair overlapping candidates even for unequal pools.
    order = sorted(offers, key=lambda key: (digest(["audit", seed, key]), key))
    return dict(off=order[:cap],
                on=[k for k in order if offers[k]["gate"] == "fired"][:cap],
                miss=[k for k in order if offers[k]["gate"] != "fired"][:cap])


def run(rows, *, total, percent=0, seed=0, cap=2, prior=None, seconds=300, used=0):
    """One matched block. A slot buys at most one pair attempt. No borrowing."""
    if type(total) is not int or not 0 <= total <= 100_000:
        raise ValueError("invalid total opportunities")
    if type(percent) is not int or not 0 <= percent <= 5:
        raise ValueError("choose an integer from 0 to 5 percent")
    if type(seed) is not int:
        raise ValueError("expected integer seed")
    if type(cap) is not int or not 1 <= cap <= 40:
        raise ValueError("review cap must be 1..40")
    if type(seconds) is not int or not 1 <= seconds <= 3600:
        raise ValueError("review time must be 1..3600 seconds per cell")
    check_window(total, percent, used)
    slots = min(40, total * percent // (100 * len(ARMS)))
    report = dict(schema=2, cap=cap, seconds=seconds, applications={}, blind_applications=[],
                  total=total, percent=percent, seed=seed, slots_per_arm=slots,
                  reserved=slots * len(ARMS), arms={}, review=[])
    if not slots:
        return report
    records, questions, domains, known = prepare(rows)
    questions, checkpoint, signals = revisit(records, questions, prior)
    report.update(checkpoint=checkpoint, signals=signals, revision=revision())
    if not questions:
        report.update(reserved=0, slots_per_arm=0, status="no_new_evidence")
        return report
    canonical = sorted([dict(r, tags=sorted(set(r["tags"]))) for r in rows], key=lambda r: r["id"])
    block = digest([2, report["revision"], canonical, signals, seed, total, percent, cap, seconds])
    report["block"] = block
    pairs = {}
    review = set()
    stream = random.Random(seed)
    stream.shuffle(questions)
    stimuli = stream.choices(records, k=slots)
    for arm in ARMS:
        store = MemoryStore(records)
        rng = random.Random(seed)
        gate = IgnitionScheduler(SalienceConfig(
            tau=5, threshold_on=1.45, threshold_off=0.6, cooldown=3,
            quota=slots, quota_window=slots + 1))
        seen, paths, offers = set(known), set(), {}
        counts = dict(duplicates=0, empty=0)
        reasons = dict(rearm_wait=0, below_threshold=0, cooldown=0, quota=0, fired=0)
        for tick, stimulus in enumerate(stimuli):
            # D retains a question for three attempts, never a proposed answer.
            index = tick // 3 if arm == "persist" else tick
            question = questions[index % len(questions)]
            cues = question.tags | stimulus.tags
            if arm == "direct":
                pair = store.query(cues, 2)
            elif arm in ("random", "exchange"):
                peers = [r for r in records if r != stimulus and
                         (arm == "random" or r.provenance != stimulus.provenance)]
                pair = [stimulus, rng.choice(peers)] if peers else []
            else:
                pair = store.associative(cues, 2, rng)
            if len(pair) != 2:
                counts["empty"] += 1
                continue
            left, right = pair
            a = rng.choice(sorted(left.tags))
            other = sorted(right.tags - {a})
            if not other:
                counts["empty"] += 1
                continue
            tags = tuple(sorted((a, rng.choice(other))))
            path = tuple(sorted((left.id, right.id)))
            if tags in seen or path in paths:
                counts["duplicates"] += 1
                continue
            paths.add(path)
            seen.add(tags)
            distant = domains[left.id] != domains[right.id]
            # Run the gate on every arm, retaining its exact counterfactual input.
            event = Event(str(tick), "offline", tick, "link", question.id)
            gate.feed(event, memory_reactivation=1.0 + 0.5 * distant)
            reasons[gate.last_decision] += 1
            key = digest([block, tags])
            offers[key] = dict(tick=tick, records=list(path), question=question.id,
                               stimulus=stimulus.id, cross_domain=distant,
                               gate=gate.last_decision, question_overlap=len(set(tags) & question.tags))
            pairs[key] = tags
        cells = select_reviews(offers, cap, seed, arm)
        for keys in cells.values():
            review.update(keys)
        report["arms"][arm] = dict(**counts, offers=offers, gate_counts=reasons, selected=cells)
    report["review"] = [dict(id=k, tags=list(pairs[k])) for k in sorted(review)]
    report["applications"], report["blind_applications"] = dream_matches(
        report["arms"]["random"]["offers"], pairs, questions, records, block, cap)
    return report


def verified_labels(ids, outcomes):
    labels = {}
    if not isinstance(outcomes, list) or len(outcomes) > len(ids):
        raise ValueError("invalid outcome batch")
    for row in outcomes:
        fields = {"id", "verified", "useful", "unexpected", "evidence", "delay_days",
                  "expectation_day", "review_seconds"}
        if not isinstance(row, dict) or set(row) != fields:
            raise ValueError("invalid review fields")
        key = label(row["id"])
        if key not in ids or key in labels:
            raise ValueError("unknown or duplicate candidate")
        label(row["evidence"])
        if (row["verified"] is not True or type(row["useful"]) is not bool
                or type(row["unexpected"]) is not bool or type(row["delay_days"]) is not int
                or type(row["expectation_day"]) is not int
                or not 0 <= row["expectation_day"] < row["delay_days"]
                or type(row["review_seconds"]) is not int or row["review_seconds"] <= 0):
            raise ValueError("invalid verification or missing prior expectation")
        labels[key] = row
    return labels


def score(report, outcomes, *, applications=False):
    """Credit only preselected draws. Never interpret missing labels as negatives."""
    ids = {v["id"] for v in report["blind_applications" if applications else "review"]}
    labels = verified_labels(ids, outcomes)
    def cost(keys):
        spent = sum(labels[k]["review_seconds"] for k in keys if k in labels)
        if spent > report["seconds"]:
            raise ValueError("review time exceeded")
        return spent

    if sum(v["review_seconds"] for v in labels.values()) > 1800:
        raise ValueError("combined review time exceeded")
    result = dict(unique=len(ids), pending=len(ids - labels.keys()),
                  review_seconds=sum(r["review_seconds"] for r in labels.values()))
    if applications:
        trials = report["applications"]
        for side in ("scheduled", "retrospective"):
            cost([t[side] for t in trials.values() if t["status"] == "paired"])
        return dict(result, paired=compare_applications(trials, labels))

    winners = {k for k, v in labels.items() if v["useful"] and v["unexpected"]}
    arms = report["arms"]
    comparisons = {}
    paired_controls = {"direct", "random"} <= arms.keys()
    for mode in ("off", "on", "miss"):
        offered = {name: {k for k, v in arm["offers"].items()
                          if mode == "off" or (v["gate"] == "fired") == (mode == "on")} for name, arm in arms.items()}
        # Even an unreviewed baseline occurrence prevents incremental credit.
        controls = offered.get("direct", set()) | offered.get("random", set())
        cells = {}
        incremental = set()
        for name, arm in arms.items():
            selected = set(arm["selected"].get(mode, ()))
            reviewed = selected & labels.keys()
            hits = reviewed & winners
            other = set().union(*(v for n, v in offered.items() if n != name))
            incremental.update(hits - controls)
            population = len(offered[name])
            coverage = len(selected) / population if population else None
            ht = 0.0 if not population else None
            if coverage and selected == reviewed:
                ht = len(hits) / coverage / report["slots_per_arm"]
            cells[name] = dict(
                coverage=coverage, ht_yield_per_slot=ht,
                offered=len(offered[name]), selected=len(selected), reviewed=len(reviewed),
                unselected=len(offered[name] - selected), pending=len(selected - reviewed),
                seconds=cost(selected), useful=sum(labels[k]["useful"] for k in reviewed),
                surprises=len(hits), exclusive=len(hits - other), beyond_controls=len(hits - controls) if paired_controls else None,
                observed_per_slot=len(hits) / report["slots_per_arm"],
                per_review=len(hits) / len(reviewed) if reviewed else None,
                delays_days=sorted(labels[k]["delay_days"] for k in hits))
        comparisons[mode] = dict(arms=cells, unique_beyond_controls=len(incremental) if paired_controls else None)
    # Stratified ratio estimate for useful candidates, not just surprising ones.
    missed = {}
    for name in arms:
        totals = []
        for mode in ("on", "miss"):
            cell = comparisons[mode]["arms"][name]
            if cell["offered"] and (cell["pending"] or not cell["coverage"]):
                totals = []
                break
            totals.append(cell["useful"] / cell["coverage"] if cell["offered"] else 0)
        missed[name] = totals[1] / sum(totals) if sum(totals) else None
    return dict(result, comparisons=comparisons, estimated_useful_miss_fraction=missed)


def read(path):
    with path.open("rb") as stream:
        data = stream.read(1_048_577)
    if len(data) > 1_048_576:
        raise ValueError("input exceeds 1 MiB")
    return json.loads(data)


def join_reviews(expected, outcomes):
    """Join a separately frozen expectation sheet. Trust its timestamp only after audit."""
    if not isinstance(expected, list) or not isinstance(outcomes, list):
        raise ValueError("expected two review arrays")
    frozen = {}
    for row in expected:
        if not isinstance(row, dict) or set(row) != {"id", "unexpected", "expectation_day"}:
            raise ValueError("invalid expectation")
        key = label(row["id"])
        if key in frozen or type(row["unexpected"]) is not bool:
            raise ValueError("duplicate or invalid expectation")
        frozen[key] = row
    joined = []
    for row in outcomes:
        if not isinstance(row, dict) or set(row) != {"id", "verified", "useful", "evidence",
                                                     "delay_days", "review_seconds"}:
            raise ValueError("outcomes cannot supply or change expectations")
        key = label(row["id"])
        if key not in frozen:
            raise ValueError("expectation missing")
        joined.append({**row, **frozen[key]})
    return joined


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--total", type=int, required=True)
    parser.add_argument("--percent", type=int, default=0)
    parser.add_argument("--used", type=int, help="previous attempts in this window")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--records", type=Path)
    parser.add_argument("--cap", type=int, default=2)
    parser.add_argument("--seconds", type=int, default=300)
    parser.add_argument("--prior", type=Path, help="previous full block for an incremental replay")
    parser.add_argument("--applications", action="store_true", help="use paired question review")
    parser.add_argument("--expectations", type=Path, help="frozen pre-verification labels")
    view = parser.add_mutually_exclusive_group()
    view.add_argument("--blind", action="store_true")
    view.add_argument("--outcomes", type=Path)
    args = parser.parse_args()
    try:
        if bool(args.outcomes) != bool(args.expectations):
            raise ValueError("supply both --expectations and --outcomes for scoring")
        if args.used is None:
            if args.percent:
                raise ValueError("declare --used for this shared window")
            args.used = 0
        check_window(args.total, args.percent, args.used)
        rows = []
        if 0 < args.percent <= 5 and 0 <= args.total <= 100_000 and args.total * args.percent >= 500:
            rows = read(args.records) if args.records else fixture(args.seed)
        prior = None
        if args.prior and rows:
            previous = read(args.prior)
            if previous["schema"] != 2 or not isinstance(previous["checkpoint"], dict):
                raise ValueError("invalid previous report")
            prior = previous["checkpoint"]
        report = run(rows, total=args.total, percent=args.percent, seed=args.seed,
                     cap=args.cap, seconds=args.seconds, prior=prior, used=args.used)
        if args.blind:
            report = report["blind_applications" if args.applications else "review"]
        elif args.outcomes:
            labels = join_reviews(read(args.expectations), read(args.outcomes))
            report = score(report, labels, applications=args.applications)
        print(json.dumps(report, sort_keys=True, ensure_ascii=False))
    except (ValueError, OSError, KeyError, TypeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
