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
from .memory import MemoryRecord, MemoryStore
from .recombination import make_world
from .salience import IgnitionScheduler, SalienceConfig

ARMS = ("direct", "random", "associate", "persist", "exchange")


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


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


def run(rows, *, total, percent=0, seed=0):
    """One matched block. A slot buys at most one pair attempt. No borrowing."""
    if type(total) is not int or not 0 <= total <= 100_000:
        raise ValueError("invalid total opportunities")
    if type(percent) is not int or not 0 <= percent <= 5:
        raise ValueError("choose an integer from 0 to 5 percent")
    if type(seed) is not int:
        raise ValueError("expected integer seed")
    slots = min(40, total * percent // (100 * len(ARMS)))
    report = dict(schema=1, total=total, percent=percent, seed=seed, slots_per_arm=slots,
                  reserved=slots * len(ARMS), arms={}, review=[])
    if not slots:
        return report
    records, questions, domains, known = prepare(rows)
    block = digest([1, sorted(rows, key=lambda r: r["id"]), seed, total, percent])
    report["block"] = block
    review = {}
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
        counts = dict(duplicates=0, empty=0, below_threshold=0)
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
            if arm in ("associate", "persist"):
                # Replaying one record pair never increases activation twice.
                event = Event(str(tick), "offline", tick, "link", question.id)
                signal = 1.0 + 0.5 * distant
                if gate.feed(event, memory_reactivation=signal) is None:
                    counts["below_threshold"] += 1
                    continue
            key = digest([block, tags])
            offers[key] = dict(tick=tick, records=list(path), question=question.id,
                               stimulus=stimulus.id, cross_domain=distant)
            review[key] = dict(id=key, tags=list(tags))
        report["arms"][arm] = dict(**counts, offers=offers)
    # Separate reviewer view: no arm, rank, frequency or activation metadata.
    report["review"] = [review[k] for k in sorted(review)]
    return report


def score(report, outcomes):
    """Delayed human/experiment labels never enter candidate generation."""
    ids = {v["id"] for v in report["review"]}
    labels = {}
    if not isinstance(outcomes, list) or len(outcomes) > len(ids):
        raise ValueError("invalid outcome batch")
    for row in outcomes:
        if not isinstance(row, dict) or set(row) != {"id", "verified", "useful", "unexpected",
                                                    "evidence", "delay_days"}:
            raise ValueError("invalid review fields")
        key = label(row["id"])
        if key not in ids or key in labels:
            raise ValueError("unknown or duplicate candidate")
        label(row["evidence"])
        if (row["verified"] is not True or type(row["useful"]) is not bool
                or type(row["unexpected"]) is not bool or type(row["delay_days"]) is not int
                or row["delay_days"] < 0):
            raise ValueError("invalid verification")
        labels[key] = row
    baseline = set(report["arms"].get("direct", {}).get("offers", {}))
    winners = {k for k, v in labels.items() if v["useful"] and v["unexpected"]}
    result = {}
    for name, arm in report["arms"].items():
        keys = set(arm["offers"])
        hits = keys & winners
        result[name] = dict(offered=len(keys), pending=len(keys - labels.keys()),
                            useful=sum(labels[k]["useful"] for k in keys & labels.keys()),
                            surprises=len(hits), beyond_direct=len(hits - baseline),
                            delays_days=sorted(labels[k]["delay_days"] for k in hits))
    return dict(unique=len(ids), pending=len(ids - labels.keys()), arms=result,
                unique_surprises_beyond_direct=len(winners - baseline))


def read(path):
    with path.open("rb") as stream:
        data = stream.read(1_048_577)
    if len(data) > 1_048_576:
        raise ValueError("input exceeds 1 MiB")
    return json.loads(data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--total", type=int, required=True)
    parser.add_argument("--percent", type=int, default=0)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--records", type=Path)
    view = parser.add_mutually_exclusive_group()
    view.add_argument("--blind", action="store_true")
    view.add_argument("--outcomes", type=Path)
    args = parser.parse_args()
    try:
        rows = []
        if 0 < args.percent <= 5 and 0 <= args.total <= 100_000 and args.total * args.percent >= 500:
            rows = read(args.records) if args.records else fixture(args.seed)
        report = run(rows, total=args.total, percent=args.percent, seed=args.seed)
        if args.blind:
            report = report["review"]
        elif args.outcomes:
            report = score(report, read(args.outcomes))
        print(json.dumps(report, sort_keys=True, ensure_ascii=False))
    except (ValueError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
