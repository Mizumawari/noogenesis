# Can idle exploration surface useful surprises?

Offline experiment for [issue #5](https://github.com/Mizumawari/noogenesis/issues/5).
The question is whether a small allocation can uncover a reproducible improvement
missed by directed search. A high proposal count, long distance between topics,
or a low average cost does not establish that. A rare useful result may arrive
weeks later. Keep unanswered proposals pending and record negative results too.

## Budget and stop conditions

No worker, model, network, scheduler or write to host state is installed.
The command runs once and exits. Omit it or set percent to zero to stop.
Only start a block when the host has spare capacity and permission to use the
records. Skip it on a safety alert, contention, a stop request or a review backlog.
Do not automatically retry a skipped block or run each arm at 5%.

The host supplies the **whole window's** opportunity count. One slot is one
attempt to form one pair, including misses and duplicates. The entire five-arm
experiment, including its control, gets at most 5% of that count. Each arm gets
`min(40, floor(total * percent / 500))` attempts. No carry-over or borrowing.
This is a per-invocation count bound, not an enforced fraction of CPU time,
tokens, money or downstream review effort. Account for repeated runs and
review costs separately. No production budget was changed.

## Reproduce

Python 3.10+, standard library. Run from the repository root.

```sh
python -m noogenesis.serendipity --total 2000 --percent 5 --seed 3 > block.json
python -m noogenesis.serendipity --total 2000 --percent 5 --seed 3 --blind > blind.json
```

Without records this reuses the synthetic recombination fixture. For an
authorized local replay add the same `--records records.json` each time.
Use 2–512 memories and questions combined, including at least two memories
and one question. Use only opaque, shareable identifiers. The tag pairs,
identifiers and even their associations can disclose information. Keep all
inputs and reports outside version control. Never export raw private records.

```json
[
  {"id":"q1","question":true,"tags":["latency"],"origin":"lab1","domain":"systems"},
  {"id":"m1","question":false,"tags":["latency","queue"],"origin":"lab1","domain":"systems"},
  {"id":"m2","question":false,"tags":["queue","triage"],"origin":"lab2","domain":"planning"}
]
```

The unit of discovery is a **tag pair to investigate**. A reviewer can ask
whether a mechanism behind one could help with the other, and specify a test
that could disprove it. The sampler does not write or execute that test.
A tiny corpus may produce no candidates.

| Arm | Selection |
|---|---|
| direct | Top two memories by tag overlap with the current question and stimulus |
| random | Random stimulus paired with a uniformly drawn different memory |
| associate | Two-hop activation with habituation, then an ignition gate |
| persist | Same as associate, holding the question for three consecutive attempts |
| exchange | Same first draw as random, with a second memory from another origin |

Each arm starts clean and sees the same stimulus sequence. Only associate
and persist use the gate. One unseen pair adds 1 unit to its question, plus
0.5 across record domains. Threshold 1.45, decay time 5 ticks, rearm below
0.6, cooldown 3 ticks. These are experimental constants. Each arm rejects
known co-occurrences and repeats of a tag pair or record pair, including
subthreshold attempts. Shared evidence can still be correlated. With only
one question persistence has no contrast. Exchange simulates access to
separately labelled pools, not communication. Synthetic origins are arbitrary.

## Review before deciding

1. Freeze the code, record snapshot, seed list, budget, expected outcomes,
   acceptance tests, review ceiling and follow-up dates before seeing results.
   For example, check again on days 7 and 30. Use the same dates for all arms.
2. Give an independent reviewer just the blind list and an approved tag
   glossary. Keep the full block with the evaluator. The blind list hides
   arms and merges duplicate pairs within a block. It does not anonymize
   tags. Mark unexpectedness against the frozen expectations before testing.
3. Pass selected ideas through the existing experiment and approval process.
   Require independent evidence of improvement versus the unchanged baseline,
   including regression checks. Enforce an equal review budget per arm or
   finish the whole pool before drawing conclusions. If overloaded, stop new
   blocks. Never count an unreviewed item as a failure.
4. Record one verified verdict per reviewed ID in a local JSON array. The
   evidence field points to a separately checked artifact. A verified
   negative uses useful=false. The program checks shape, not truth or reviewer
   identity. Use the exact ID from blind.json. Start with an empty array.

```json
[{"id":"replace-with-blind-id","verified":true,"useful":false,"unexpected":true,"evidence":"trial/42","delay_days":7}]
```

```sh
python -m noogenesis.serendipity --total 2000 --percent 5 --seed 3 --outcomes outcomes.json
```

The scorer reruns the frozen block. Changing a seed, input or budget changes
candidate IDs. Keep the same code revision. A surprise must be both useful
and unexpected. The primary count is unique surprises outside the direct
arm in that block. A shared success can count for several arms, so do not
sum arm totals. Across blocks deduplicate the underlying improvement and
check the real operational baseline before crediting a discovery.

Report review coverage, time to evidence, largest verified effect with its
units, total costs and ordinary-work regressions. No automatic promotion.
If a completed matched trial finds no incremental value over direct and
random controls, or disrupts normal work, do not expand the allocation.
Partial review or a small sample cannot exclude rare benefits.

## Structural smoke test

Run the following to count candidates and overlap within each seed.

```sh
python - <<'PY'
from collections import Counter
from noogenesis.serendipity import ARMS, fixture, run
counts = {arm: Counter() for arm in ARMS}
for seed in range(20):
    arms = run(fixture(seed), total=2000, percent=5, seed=seed)["arms"]
    direct = arms["direct"]["offers"].keys()
    for arm, result in arms.items():
        keys = result["offers"].keys()
        counts[arm].update(offered=len(keys), outside_direct=len(keys - direct))
print(counts)
PY
```

On Python 3.12, 400 attempts per arm across 20 synthetic blocks:

| Arm | Offered | Outside direct |
|---|---:|---:|
| direct | 95 | 0 |
| random | 317 | 312 |
| associate | 92 | 89 |
| persist | 98 | 97 |
| exchange | 316 | 314 |

Random replay produced more candidates than either gated strategy.
No usefulness labels were collected. No conclusion about creativity,
long-term gains or superiority of persistent interest follows from this run.
