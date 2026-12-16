# Can idle exploration surface useful surprises?

Offline experiment for [issue #5](https://github.com/Mizumawari/noogenesis/issues/5).
The question is whether a small allocation can uncover a reproducible improvement
missed by directed search. A high proposal count, long distance between topics,
or a low average cost does not establish that. A rare useful result may arrive
weeks later. Keep unanswered proposals pending and record negative results too.

## Budget and stop conditions

One manual block per window: choose either serendipity or transition.
Both share one 5% limit, never 5% each. For a new nonzero CLI run, declare
previously spent opportunities with --used. Only zero permits a new block.
Use the original declaration when replaying that same frozen experiment.
This is a caller-supplied guard, not a cross-process lock. The host must
serialize runs, prevent resets and enforce real resource limits. At 4,000
opportunities, running both full designs would consume 392 slots (9.8%).
No daemon or automatic promotion. Skip on alerts, contention or backlog.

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
python -m noogenesis.serendipity --total 2000 --percent 5 --used 0 --seed 3 > block.json
python -m noogenesis.serendipity --total 2000 --percent 5 --used 0 --seed 3 --blind > blind.json
```

Without records this reuses the synthetic recombination fixture. For an
authorized local replay add the same `--records records.json` each time.
Use 3–512 memories and questions combined, including at least two memories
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
| associate | Two-hop activation with habituation; paired gate views as in all arms |
| persist | Same as associate, holding the question for three consecutive attempts |
| exchange | Same first draw as random, with a second memory from another origin |

## Paired gates (schema 2)

Each arm sees the same stimulus sequence. Keep **all** eligible pairs in
`offers` before gating. Read each sequence twice conceptually: off accepts
all pairs, on accepts only those with `gate == "fired"`. There is no second
draw. Each arm has an independent scheduler, identical settings and a shared
within-arm random path for the counterfactual. Gate decisions never change
subsequent retrieval. This isolates immediate filtering, not closed-loop
learning. Schema 1 labels and counts must not be pooled with schema 2.

One unseen pair adds 1 unit to its question, plus 0.5 across record domains.
Threshold 1.45, decay time 5 ticks, rearm below 0.6, cooldown 3 ticks.
The scheduler's event weight here is zero. A single distant pair clears
threshold while a local pair requires accumulation. Most rejections in the
synthetic example are rearm waits, not weak signals. Report these separately
from threshold, cooldown and quota. Domain selection and frequency limiting
are design effects. Do not infer creative merit from distance. A question
schedule can also affect which questions are covered. One question alone
provides no persistence contrast.

Within an arm, prior co-occurrences, repeated pairs and repeated record paths
are excluded before the gate. Correlated records may still share evidence.
Origins in the synthetic fixture are arbitrary partitions. No peers are contacted.

## A separate question: what if an idea comes first?

Keep the random arm's pairs **unchanged**. For up to K of them, compare
the scheduled question with a question matched only after drawing the pair.
Maximize shared tags, then prefer a bridge through a third memory linking
the pair to a different tag on the question. Break ties by a stable hash.
Retain unmatched and same-question counts. Only differing assignments produce
a paired trial. No additional generation slots are needed. Do not count an
assignment to a different question as a new tag-pair discovery.

```sh
python -m noogenesis.serendipity --total 2000 --percent 5 --used 0 --seed 3 --applications --blind
```

Use an approved glossary to turn each application into a testable idea.
Give each side the same space and time for four fields: proposed transfer,
mechanism, falsifier, smallest check. Hide method, provenance and arm from
reviewers. Use separate randomized reviewers where seeing the other half
would bias assessment. Review both applications, including negatives.
`--applications` with scoring reports retrospective-only, scheduled-only,
both and neither by **verified usefulness**. Incomplete pairs stay pending.
Tag matching is a proxy for discovering a use, not mathematical reasoning.

## Between windows

Supply `--prior block.json` with the next authorized snapshot. Only questions
still marked open participate. A question is keyed by ID and normalized tag
set. It re-enters on a new overlapping memory tag set; renaming or reordering
the same evidence does not qualify. New or revised questions start fresh.
Check `signals` for a count and up to eight supporting opaque IDs. When no
question qualifies there are zero reserved attempts. Omit a resolved question
from the next input. Reintroducing it after omission starts a new history.
Keep the last eligible checkpoint or the no-new-evidence report; a disabled
run does not emit a checkpoint. Checkpoints are local input, not authoritative
state. They track tag sets, not independence, truth, or previous outcomes.
The size checks also cap each question at 1,024 fingerprints and the whole checkpoint at 6,000. A legal row count can still hit these limits.
Different evidence with identical tags may be missed. A changed question set
also changes the sampled population. Do not compare windows as matched arms.
No timer, network, automatic resumption or modification of an existing task.

## Review before deciding

Freeze code, inputs, seed list, follow-up dates, acceptance tests, review
ceiling and the minimum useful effect before unblinding. Supply identical
flags (including the same prior, if used) to regenerate a block. IDs include
source hashes, canonicalized inputs, settings and question signals. A local
file digest is not a signature. Keep the original block for audit.

- `--cap 2` selects at most two per arm per gate setting by a seeded
  permutation shared by the off, fired (on) and unfired (miss) samples, before review. Default maximum 20 distinct blind pairs, plus at most
  four separately budgeted application reviews. The unit of comparison is
  a cell. Selection is correlated across cells; one shared pair gets one
  verdict. Only cells selecting it receive credit. The blind list hides arm
  and frequency, not the content or identity of tags.
- `--seconds 300` rejects submitted reviews exceeding 300 cumulative seconds
  per cell or application side. Shared reviews count fully in each selecting
  cell but once in the overall cost. A host must enforce a real wall-clock
  stop and any stricter aggregate limit. An offline validator cannot recover
  time already spent. Log costs of unguided work separately.
- Record unexpectedness before verification in an independent timestamped
  artifact. Keep evidence for verification separate. Below are two JSON
  arrays with placeholder IDs. Use IDs from the corresponding blind view.
  A negative finding uses useful=false. Rerun with cumulative data. Days
  are integers from block start. This coarse protocol requires verification
  on a later day. Code checks ordering and shape, not clock authenticity,
  reviewer independence or truth. Use empty arrays to test pending results.

```json
[{"id":"replace-with-blind-id","unexpected":true,"expectation_day":0}]
```

```json
[{"id":"replace-with-blind-id","verified":true,"useful":false,"evidence":"trial/42","delay_days":30,"review_seconds":60}]
```

```sh
python -m noogenesis.serendipity --total 2000 --percent 5 --used 0 --seed 3 --expectations frozen.json --outcomes outcomes.json
```

A surprise requires both usefulness and prior unexpectedness. Overlap diagnostic only (beyond_controls):
unique reviewed surprises absent from **all offers of direct and random**
in the same gate condition. Even an unreviewed control occurrence prevents
incremental credit. Exclusive means absent from every other arm. Never add
overlapping cells. Observed surprises per opportunity are a lower bound on
observed yield under the cap; per-review precision is null without verdicts.
Unselected and pending items remain distinct. For causal comparisons report
selection coverage and paired uncertainty. Report both controls separately.

Use day 7 for workload checks only. Freeze day 30 as the primary analysis
and days 60 and 90 as delayed follow-ups; record censoring and time to verification. Separate occurrence
from impact conditional on success. Do not stop on early zeros, repeatedly
peek for significance, or infer long-term benefit from count differences.
Deduplicate underlying improvements across blocks. Keep downstream tests
under their existing registration and independent approval process. Include
all attempted tests in the relevant multiplicity correction. No automatic
promotion, change to production, or budget expansion.

## Blind audit of missed opportunities

One common pseudorandom priority per (seed, candidate ID) gives all arms
the same relative order on shared candidates. Equal candidate and firing
sets at equal caps must select identical samples. This pairing applies
within a frozen block only. The shared order gives the first K overall
(off), first K fired (on) and first K not fired (miss). Off is a subset
of the union of on and miss, so this adds no extra review slots. The
blind view deduplicates and hides the strata. Review every selected item.
The scorer rejects more than 1,800 reported seconds in one submission.
This cannot time actual work or add up separate submissions; the host
must share the 30-minute ceiling across views, including applications.

Coverage = selected / eligible in each stratum. With complete labels,
ht_yield_per_slot = useful unexpected hits / coverage / slots. This is
an inverse-probability estimate under the randomized sampling design.
The estimated fraction of useful items missed divides the expanded useful
count in miss by the sum from on and miss. This ratio is noisy for small
K. Missing verdicts or no estimated useful items leave it null. Never sum
off with on or miss. Count a shared success once per selecting arm and once
in the union. Across windows deduplicate the underlying transfer before
crediting it, even if a new fingerprint gives it a different ID. Keep any
downstream scoring within existing approval and multiplicity accounting.

Across blocks, **ratio of sums is mandatory**. For each arm and complete
block compute M = useful_miss / coverage_miss and F = useful_on / coverage_on
from the corresponding comparison cells. Empty strata contribute zero.
Report sum(M) / sum(M + F), null if the pooled denominator is zero.
Retain complete zero-yield blocks. Mark incomplete blocks pending and
report their count. Never average block ratios: a synthetic stress test
gave 34.86% vs 22.22% (+12.64 percentage points), not a universal offset.
Resample whole matched blocks for bootstrap intervals. Off overlaps both
strata and is excluded from this ratio.

## Reproduction on synthetic tags

```sh
python - <<'PY'
from collections import Counter
from noogenesis.serendipity import ARMS, fixture, run
counts = {arm: Counter() for arm in ARMS}
applications = Counter()
for seed in range(20):
    block = run(fixture(seed), total=2000, percent=5, seed=seed)
    for arm, result in block["arms"].items():
        counts[arm].update(result["gate_counts"])
        counts[arm]["off"] += len(result["offers"])
    applications.update(t["status"] for t in block["applications"].values())
print(counts, applications)
PY
```

Python 3.12, 400 scheduled attempts per arm. Both modes use the same draws.

| Arm | Gate off | Fired | Rearm wait | Below threshold |
|---|---:|---:|---:|---:|
| direct | 95 | 67 | 23 | 5 |
| random | 317 | 84 | 233 | 0 |
| associate | 242 | 92 | 145 | 5 |
| persist | 244 | 98 | 141 | 5 |
| exchange | 316 | 81 | 235 | 0 |

No cooldown or quota denials in this run. With K=2 the 40 random draws for
application matching produced 23 different assignments, 10 unchanged and
7 unmatched. Sampling depends on the code fingerprint. No usefulness labels
were collected. Neither random nor persistent search has demonstrated a
utility advantage.
