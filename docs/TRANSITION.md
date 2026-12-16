# Does the order of attention states matter?

An offline extension of [bounded exploration](SERENDIPITY.md) for issue #5.
The hypothesis is that broad, low-resolution retrieval followed by a rise
in sensitivity before attention narrows can surface useful connections.
These are engineering variables. No human sleep or brain state is measured.

## Run one authorized window

Python 3.10+, standard library, no models, external calls or background jobs.
Use this **instead of** the other experiment for a window. The cap is not
shared across processes. The host must prevent duplicate spending, stop on
contention, alerts or review backlog, and enforce time and resource limits.
Default share zero. At most 5% of declared pair opportunities across all
12 arms together. Each gets min(16, floor(total × percent / 1200)) attempts.
No borrowing. Every continuation, duplicate and empty draw uses a slot.
A 4,000-opportunity window at 5% permits 192 attempts. Smaller blocks may
not sample an entire wave. Preserve the same source, input and flags to replay.

```sh
python -m noogenesis.transition --total 4000 --percent 5 --seed 3 > block.json
python -m noogenesis.transition --total 4000 --percent 5 --seed 3 --blind > blind.json
python -m noogenesis.transition --total 4000 --percent 5 --seed 3 --capture fork 2 > cue.json
```

Without --records this uses synthetic tags. For authorized local data use
the [record format](SERENDIPITY.md) with an additional **motifs** array of
1–8 opaque identifiers per record and question (max 256 rows). Example row:

```json
{"id":"m8","origin":"pool2","question":false,"domain":"logistics","tags":["delay","batch"],"motifs":["friction","accumulation"]}
```

Define shared abstract motifs independently before evaluation. Synthetic
motifs reuse numeric suffixes across topics. They are artificial connections,
not inferred meanings. The three views are motifs, domain, and detailed tags.
Keep all exports local. A blind list removes arm names, not sensitive tags.

## Dynamics and controls

On each synchronous step the field combines 15% retained activation,
45% average activity of other records sharing a feature, 30% attention
input and 10% common seeded noise. Attention blends the current question
with a mixture of stimulus (75%) and all open questions (25%).
Resolution x interpolates normalized weights (1−x, 2 min(x,1−x), x)
over the three views. Breadth controls how many records survive. Two
different records are sampled in proportion to squared activation.
Arousal changes detection only. The same stimulus, question and per-tick
noise streams are provided across arms.

The common scheduler receives arousal × (1 + mean activation + mean positive
rise) for each new pair. It integrates by question with decay time 3,
thresholds 1.1 and 0.65, cooldown 2. There is no cross-domain bonus. Repeated
record paths, known co-occurrences and repeated pairs cannot recharge it.
The gate-off view keeps eligible pairs before filtering. Unlike the original
five-arm study, this protocol uses a different detector and random stream.
Do not combine their raw counts.

| Contrast | What to test |
|---|---|
| direct / random / associate | Tag query, uniform draw, spreading retrieval with habituation |
| diffuse / alert_wide | Identical broad draw, only low vs high sensitivity differs |
| wake / drift | One ramp and its reverse |
| midpoint | Hold the high-sensitivity, still broad intermediate state |
| cycle / shuffle | Repeat a wave vs the exact same state multiset in randomized order |
| cycle / aligned | Same draws with early sensitivity vs sensitivity tracking resolution |
| fork / cycle | At first eligible ignition, split the remaining slots between broad and focused continuations vs continuing the wave |

The fork copies the field and gate state, then alternates branches under
one remaining budget. Global time advances during both lanes. Novelty
exclusions remain shared. The two lanes see different subsequent ticks.
This is a test of a branching policy, not two independent repetitions.
In fork alone the gate determines the branch point, so its off column
measures prefilter volume on the triggered path, not a no-trigger policy.

## Capture without interpretation

Find a fired tick in arms → arm name → trace. Reissue the same command
with --capture ARM TICK. Check the fingerprint against the trace. A capture
stores activation before and after, recent context, motifs and observed
tag-set hashes. It has no interpretation. Replay starts from the frozen
input, not from an unverified serialized process. A missing ignition fails.

```sh
python -m noogenesis.transition --total 4000 --percent 5 --revisit cue.json --records updated.json
```

This read-only comparison does not generate new pairs. A previously unseen
tag set can bridge the captured pair by containing both tags or by touching
a distinct motif from each side. Identical or renamed content is ignored.
Matches are relative to the original snapshot. Repeating the same comparison
returns the same references. No implicit state update, alert, acceptance
or automatic task resumption follows. A new tag set need not be independent
evidence. A missing bridge is not a negative utility label.

## Evaluate

Use the frozen expectations, verified outcomes and limits from
[SERENDIPITY.md](SERENDIPITY.md). Replace the module name with
`noogenesis.transition` and keep all generation flags fixed. No application
mode in this replay. At the default cap of two per cell the union has at most
48 reviews. Select a smaller cap or skip a window if review time is scarce.

```sh
python -m noogenesis.transition --total 4000 --percent 5 --seed 3 --expectations frozen.json --outcomes outcomes.json
```

Predeclare cycle vs shuffle as the order test. Use verified useful surprises
outside direct and random, measured per opportunity and per completed review.
Treat other contrasts as exploratory. If an advantage disappears under
matched review effort, or workload degrades, do not expand the allocation.
Trace and control counts are diagnostics; high sensitivity can mechanically
increase firing. Do not tune the detector on these seeds and claim validation.

## Synthetic check

Python 3.12, 20 seeds, 320 scheduled attempts per arm. Columns show raw
eligible pairs, fired pairs, then fired pairs absent from both direct and
random fired sets within each seed.

| Arm | Raw | Fired | Outside controls |
|---|---:|---:|---:|
| direct | 72 | 14 | 0 |
| random | 265 | 79 | 0 |
| associate | 183 | 47 | 47 |
| diffuse | 244 | 0 | 0 |
| wake | 219 | 117 | 117 |
| drift | 211 | 132 | 130 |
| alert_wide | 244 | 161 | 161 |
| cycle | 213 | 143 | 141 |
| shuffle | 224 | 148 | 144 |
| fork | 206 | 174 | 170 |
| midpoint | 229 | 188 | 187 |
| aligned | 213 | 37 | 36 |

No utility labels collected. Cycling did not exceed shuffled order in
firing count. The intermediate setting fired most often. Neither is
evidence for or against the usefulness of a transition.

```sh
python - <<'PY'
from collections import Counter
from noogenesis.transition import ARMS, run, synthetic
summary = {a: Counter() for a in ARMS}
for seed in range(20):
    arms = run(synthetic(seed), seed=seed, total=4000, percent=5)["arms"]
    def fired(a):
        return {k for k, v in arms[a]["offers"].items() if v["gate"] == "fired"}
    controls = fired("direct") | fired("random")
    for a in ARMS:
        summary[a].update(raw=len(arms[a]["offers"]), fired=len(fired(a)),
                          outside=len(fired(a) - controls), fork=int(arms[a]["fork_at"] is not None))
for key, row in summary.items():
    print(key, dict(row))
PY
```
