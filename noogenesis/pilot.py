"""Manual synthetic-only pilot. No model, host scheduler or real inputs."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import random
import secrets
import sys

from . import serendipity as replay, transition
from .incubation import digest

DAYS = (30, 60, 90)
MODES = ("on", "miss", "off")
FIELDS = ("hypothesis", "mechanism", "formalization", "falsifier", "minimum_check")
ENGINES = {"transition": transition.PANELS["core"], "replay": replay.ARMS}
# Pool withholds an arm's conclusion when more than this share of its unique
# sampled forms still lack a verdict (not yet reviewed or verdict delayed).
MAX_MISSING = 0.20


def claim(path, entry):
    """Serialize both engines on one trusted local POSIX file. Fail closed."""
    import fcntl
    import stat
    fd = os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "a+b") as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode) or os.fstat(fd).st_mode & 0o077:
            raise ValueError("expected a private regular local file")
        fcntl.flock(fd, fcntl.LOCK_EX)
        stream.seek(0)
        for line in stream:
            if not line.endswith(b"\n") or len(line) > 4096:
                raise ValueError("incomplete ledger")
            old = json.loads(line)
            if old["reservation"] != digest({k: v for k, v in old.items() if k != "reservation"}):
                raise ValueError("invalid reservation checksum")
            if old["window"] == entry["window"]:
                raise ValueError("window already reserved")
        stream.write(json.dumps(entry, sort_keys=True).encode() + b"\n")
        stream.flush()
        os.fsync(fd)


def start(ledger, window, engine, total, percent=0, seed=None):
    # An omitted seed is drawn from the OS CSPRNG so public code cannot replay
    # the arm/mode map from forms. Explicit seeds are for plumbing replays only.
    source = "explicit" if seed is not None else "random"
    if seed is None:
        seed = secrets.randbelow(2**63)
    if engine not in ENGINES or type(seed) is not int or not 0 <= seed < 2**63:
        raise ValueError("invalid engine or seed")
    if type(total) is not int or not 0 <= total <= 100000 or type(percent) is not int or not 0 <= percent <= 5:
        raise ValueError("invalid allocation")
    n = len(ENGINES[engine])
    slots = min(16 if engine == "transition" else 40, total * percent // (100 * n))
    if not slots:
        return {"reserved": 0, "status": "disabled"}
    if engine == "transition" and slots < 8:
        raise ValueError("need a complete wave")
    entry = dict(window=replay.label(window), engine=engine, total=total, percent=percent,
                 seed=seed, seed_source=source, used=0, reserved=slots * n, revision=replay.revision(),
                 pilot=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                 transition=hashlib.sha256(Path(transition.__file__).read_bytes()).hexdigest())
    entry["reservation"] = digest(entry)
    claim(ledger, entry)
    if engine == "transition":
        raw = transition.run(transition.synthetic(seed), total=total, percent=percent,
                             seed=seed, panel="core")
    else:
        raw = replay.run(replay.fixture(seed), total=total, percent=percent, seed=seed)
    if raw["reserved"] != entry["reserved"]:
        raise ValueError("allocation mismatch")
    # Remap IDs only after the paired draws. Reviewers never see the arm map.
    block = digest([entry["reservation"], raw["block"]])
    ids = {r["id"]: digest([block, r["id"]]) for r in raw["review"]}
    forms = [dict(id=ids[r["id"]], tags=r["tags"], status="pending",
                  **dict.fromkeys(FIELDS)) for r in raw["review"]]
    cells = {}
    for name, arm in raw["arms"].items():
        selected = arm["selected"]
        fired = arm["gate_counts"]["fired"] if "gate_counts" in arm else sum(
            r["gate"] == "fired" for r in arm["offers"].values())
        size = len(arm["offers"])
        cells[name] = dict(population=dict(on=fired, miss=size-fired, off=size),
                           samples={m: [ids[k] for k in selected[m]] for m in MODES})
    artifact = dict(entry, block=block, slots=slots, cells=cells, forms=sorted(forms, key=lambda x: x["id"]))
    return dict(artifact, checksum=digest(artifact))


def checked(block):
    if block.get("checksum") != digest({k: v for k, v in block.items() if k != "checksum"}):
        raise ValueError("invalid block checksum")
    return block


def validate_forms(block, forms):
    expected = {r["id"]: r["tags"] for r in block["forms"]}
    if not isinstance(forms, list) or len(forms) != len(expected):
        raise ValueError("incomplete forms")
    ready = set()
    for row in forms:
        if not isinstance(row, dict) or set(row) != {"id", "tags", "status", *FIELDS}:
            raise ValueError("invalid form")
        key = replay.label(row["id"])
        if key not in expected or expected.pop(key) != row["tags"]:
            raise ValueError("unknown, duplicated or edited candidate")
        if row["status"] == "proposed":
            if not all(isinstance(row[f], str) and 0 < len(row[f].strip()) <= 500
                       and len(row[f]) <= 500 for f in FIELDS):
                raise ValueError("incomplete hypothesis")
            ready.add(key)
        elif row["status"] not in ("pending", "incubating") or any(row[f] is not None for f in FIELDS):
            raise ValueError("invalid pending form")
    return ready


def seed_digest(seed):
    """Reports carry this instead of the raw seed; pool uses it to reject reuse."""
    return digest(["pilot-seed", seed])


def evaluate(block, forms, expectations, outcomes, day):
    if day not in DAYS:
        raise ValueError("unknown horizon")
    ready = validate_forms(checked(block), forms)
    labels = replay.verified_labels(ready, replay.join_reviews(expectations, outcomes))
    seconds = sum(v["review_seconds"] for v in labels.values())
    if seconds > 1800:
        raise ValueError("review budget exceeded")
    # Incubating forms are complete at this horizon: useful=0 in the denominator.
    # Only unreviewed (pending) forms and verdicts delayed past the horizon are missing.
    incubating = {r["id"] for r in forms if r["status"] == "incubating"}
    observed = dict.fromkeys(incubating, 0)
    surprise = dict.fromkeys(incubating, 0)
    for k, v in labels.items():
        if v["delay_days"] <= day:
            observed[k] = int(v["useful"])
            surprise[k] = int(v["useful"] and v["unexpected"])
    arms = {}
    for name, cell in block["cells"].items():
        samples = cell["samples"]
        # The 300 s cap applies per cell (one arm x mode stratum). The matched
        # prefix and the deduplicated arm union are aggregates, not cells.
        for m in MODES:
            if sum(labels[k]["review_seconds"] for k in samples[m] if k in labels) > 300:
                raise ValueError("cell budget exceeded")
        def count(keys):
            return dict(n=len(keys), pending=sum(k not in observed for k in keys),
                        useful=sum(observed.get(k, 0) for k in keys),
                        surprises=sum(surprise.get(k, 0) for k in keys))
        # Q1 uses matched sample sizes. Estimation uses every stratified review.
        k = min(map(len, samples.values()))
        arms[name] = dict(population=cell["population"],
                          all={m: count(samples[m]) for m in MODES},
                          matched={m: count(samples[m][:k]) for m in MODES},
                          unique=count(sorted({x for m in MODES for x in samples[m]})))
    return dict(window=block["window"], block=block["block"], day=day,
                engine=block["engine"], seed_digest=seed_digest(block["seed"]), slots=block["slots"],
                version=digest([block["pilot"], block["revision"], block["transition"]]),
                proposed=len(ready), incubating=len(incubating),
                pending=len(forms)-len(observed), arms=arms,
                review_seconds=seconds)


def expanded(arm, mode, fill=None):
    """Expand a stratum to its population. fill=0/1 imputes every missing
    verdict as not useful/useful for sensitivity bounds; None requires none."""
    row = arm["all"][mode]
    size = arm["population"][mode]
    if not size:
        return 0
    if not row["n"]:
        return None if fill is None else fill * size
    if row["pending"] and fill is None:
        return None
    return (row["useful"] + (fill or 0) * row["pending"]) * size / row["n"]


def bounds(arms):
    """Extreme-imputation bounds on the pooled missed fraction (ratio of sums)."""
    def ratio(miss, fired):
        m = math.fsum(expanded(a, "miss", miss) for a in arms)
        f = math.fsum(expanded(a, "on", fired) for a in arms)
        return m / (m + f) if m + f else None
    return [ratio(0, 1), ratio(1, 0)]


def interval(values):
    """Percentile bootstrap of paired block totals; retain zero-yield blocks."""
    num = math.fsum(n for n, _ in values)
    den = math.fsum(d for _, d in values)
    stats = dict(blocks=len(values), numerator=num, denominator=den,
                 estimate=num / den if den else None, ci95=None, valid_draws=0)
    if len(values) < 2 or not den:
        return stats
    rng = random.Random(413)
    draws = []
    for _ in range(1000):
        sample = rng.choices(values, k=len(values))
        divisor = math.fsum(d for _, d in sample)
        if divisor:
            draws.append(math.fsum(n for n, _ in sample) / divisor)
    stats["valid_draws"] = len(draws)
    if len(draws) >= 950:
        draws.sort()
        stats["ci95"] = [draws[int(p * (len(draws)-1))] for p in (.025, .975)]
    return stats


def pool(reports):
    if not 1 <= len(reports) <= 100:
        raise ValueError("expected 1..100 reports")
    # Legacy reports carried the raw seed; compare both forms by digest.
    seeds = [r["seed_digest"] if "seed_digest" in r else seed_digest(r["seed"]) for r in reports]
    if len(set(seeds)) != len(reports):
        raise ValueError("duplicate window, seed or block")
    for key in ("window", "block"):
        if len({r[key] for r in reports}) != len(reports):
            raise ValueError("duplicate window, seed or block")
    for key in ("day", "engine", "version", "slots"):
        if len({r[key] for r in reports}) != 1:
            raise ValueError("incompatible reports")
    first = reports[0]
    reports = sorted(reports, key=lambda r: r["window"])
    result = dict(day=first["day"], blocks=len(reports), synthetic_only=True,
                  pipeline_only=len(reports) < 50, arms={})
    for name in ENGINES[first["engine"]]:
        arms = [r["arms"][name] for r in reports]
        totals = [(expanded(a, "miss"), expanded(a, "on")) for a in arms]
        complete = [(m, m+f) for m, f in totals if m is not None and f is not None]
        matched = [a["matched"] for a in arms if all(
            a["matched"][k]["n"] and not a["matched"][k]["pending"] for k in MODES)]
        targets = sum(a["unique"]["n"] for a in arms)
        missing = sum(a["unique"]["pending"] for a in arms)
        rate = missing / targets if targets else None
        estimate = interval(complete)
        result["arms"][name] = dict(
            miss_fraction=estimate, incomplete=len(arms)-len(complete),
            sensitivity_bounds=bounds(arms), missing=missing, targets=targets,
            missing_rate=rate, max_missing=MAX_MISSING,
            conclusion="withheld" if rate is None or rate > MAX_MISSING
            or estimate["estimate"] is None else "reportable",
            matched_blocks=len(matched), matched_rates={m: interval(
                [(a[m]["useful"], a[m]["n"]) for a in matched]) for m in MODES},
            matched_surprise_rates={m: interval(
                [(a[m]["surprises"], a[m]["n"]) for a in matched]) for m in MODES})
    if first["engine"] == "transition":
        pairs = []
        for r in reports:
            a, b = (r["arms"][k]["all"]["off"] for k in ("cycle", "shuffle"))
            if a["n"] and b["n"] and not (a["pending"] or b["pending"]):
                pairs.append((a["useful"]/a["n"] - b["useful"]/b["n"], 1))
        result["cycle_minus_shuffle_per_review"] = interval(pairs)
    return result


def cell(text):
    return str(text).replace("\\", "\\\\").replace("|", "\\|").replace("\n", " ")


def listing(source, glossary=None):
    """Read-only Markdown view of blind forms. Prints only id prefix, tags and status."""
    rows = checked(source)["forms"] if isinstance(source, dict) else source
    if not isinstance(rows, list) or not all(
            isinstance(r, dict) and {"id", "tags", "status"} <= set(r) for r in rows):
        raise ValueError("expected blind forms or a block")
    if glossary is not None and not (isinstance(glossary, dict) and all(
            isinstance(k, str) and isinstance(v, str) for k, v in glossary.items())):
        raise ValueError("glossary must map tags to text")
    lines = ["| id | tags | status |", "|---|---|---|"]
    tags = set()
    for r in sorted(rows, key=lambda x: x["id"]):
        tags.update(map(str, r["tags"]))
        lines.append(f"| {cell(replay.label(r['id'])[:8])} | "
                     f"{cell(', '.join(map(str, r['tags'])))} | {cell(r['status'])} |")
    lines += ["", "| tag | meaning |" if glossary is not None else "| tag |",
              "|---|---|" if glossary is not None else "|---|"]
    for tag in sorted(tags):
        lines.append(f"| {cell(tag)} | {cell(glossary.get(tag, '(unglossed)'))} |"
                     if glossary is not None else f"| {cell(tag)} |")
    return "\n".join(lines) + "\n"


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="mode", required=True)
    launch = commands.add_parser("start")
    launch.add_argument("--ledger", type=Path, required=True)
    launch.add_argument("--window", required=True)
    launch.add_argument("--engine", choices=ENGINES, required=True)
    launch.add_argument("--total", type=int, required=True)
    launch.add_argument("--percent", type=int, default=0)
    launch.add_argument("--seed", type=int, default=None,
                        help="plumbing replay only; omit for a blind run")
    commands.add_parser("blind").add_argument("block", type=Path)
    review = commands.add_parser("evaluate")
    for field in ("block", "forms", "expectations", "outcomes"):
        review.add_argument(field, type=Path)
    review.add_argument("--day", type=int, required=True, choices=DAYS)
    commands.add_parser("pool").add_argument("reports", type=Path, nargs="+")
    view = commands.add_parser("list", help="read-only Markdown table of forms")
    view.add_argument("forms", type=Path)
    view.add_argument("--glossary", type=Path)
    args = vars(cli.parse_args())
    mode = args.pop("mode")
    try:
        if mode == "start":
            result = start(**args)
        elif mode == "blind":
            result = checked(replay.read(args["block"]))["forms"]
        elif mode == "list":
            glossary = None if args["glossary"] is None else replay.read(args["glossary"])
            sys.stdout.write(listing(replay.read(args["forms"]), glossary))
            return
        elif mode == "evaluate":
            result = evaluate(**{k: replay.read(v) if k != "day" else v for k,v in args.items()})
        else:
            if len(args["reports"]) > 100:
                raise ValueError("too many reports")
            result = pool([replay.read(path) for path in args["reports"]])
        print(json.dumps(result, ensure_ascii=False, sort_keys=True, allow_nan=False))
    except (OSError, ValueError, TypeError, KeyError, ZeroDivisionError) as exc:
        cli.error(str(exc))


if __name__ == "__main__":
    main()
