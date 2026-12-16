# Does the order of attention states matter?

An offline extension of [bounded exploration](SERENDIPITY.md) for issue #5.
The hypothesis is that broad, low-resolution retrieval followed by a rise
in sensitivity before attention narrows can surface useful connections.
These are engineering variables. No human sleep or brain state is measured.

## Run one authorized window

One manual block per window: choose either serendipity or transition.
Both share one 5% limit, never 5% each. For a new nonzero CLI run, declare
previously spent opportunities with --used. Only zero permits a new block.
Use the original declaration when replaying that same frozen experiment.
This is a caller-supplied guard, not a cross-process lock. The host must
serialize runs, prevent resets and enforce real resource limits. At 4,000
opportunities, running both full designs would consume 392 slots (9.8%).
No daemon or automatic promotion. Skip on alerts, contention or backlog.

Python 3.10+, standard library, no models, external calls or background jobs.
The CLI defaults to the core panel (random, midpoint, cycle, shuffle).
The full panel is the 12-arm diagnostic. The null panel compares direct
with two independent random streams. The Python API defaults to full for
research reproduction. Each arm gets min(16, floor(total × percent /
(100 × arm count))) attempts. At 4,000 opportunities and 5%, core uses
64 slots, full 192 and null 48. Unused opportunities expire. Default
share zero. Fork continuations, duplicates and empty draws consume slots.

The following are alternative views of one synthetic diagnostic block:

```sh
python -m noogenesis.transition --total 4000 --percent 5 --used 0 --panel full --seed 3 > block.json
python -m noogenesis.transition --total 4000 --percent 5 --used 0 --panel full --seed 3 --blind > blind.json
python -m noogenesis.transition --total 4000 --percent 5 --used 0 --panel full --seed 3 --capture fork 2 > cue.json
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
| cycle / delayed | Circular one-tick delay of sensitivity only, with identical sensitivity distribution |
| fork / cycle | At first eligible ignition, split the remaining slots between broad and focused continuations vs continuing the wave |

Every question deck is independently reshuffled, with a shared seed
stream across arms. For eight questions the next deck is constrained to
avoid repeating any question at the same wave position. This extra constraint
only applies to eight questions. The three-question fixture never uses it. Check question
coverage across seeds. Finite schedules can still be imbalanced. Shuffle
holds endpoints, state counts and zero consecutive repeats fixed. If no
distinct order is found, order_contrast is false; exclude that window
from order comparisons. Short fragments are not complete waves.

The fork copies the field and gate state, then alternates branches under
one remaining budget. Global tick indexes the inputs. Each lane inherits the fork time and
advances its own gate clock by one per assigned attempt, including empty
and duplicate draws. Decay, cooldown and quota use local_tick. Novelty
exclusions remain shared. The two lanes see different subsequent ticks.
Fork is portfolio exploration with shared seen/paths deduplication. It is
excluded from the primary analysis. Its lanes cannot support an independent
branch comparison. Clock and gate-sharing mutations moved firing counts by
roughly 30% in either direction in the initial sensitivity check.
In fork alone the gate determines the branch point, so its off column
measures prefilter volume on the triggered path, not a no-trigger policy.

## Capture without interpretation

Find a fired tick in arms → arm name → trace. Reissue the same command
with --capture ARM TICK. Check the fingerprint against the trace. A capture
stores activation before and after, recent context, motifs and observed
tag-set hashes. It has no interpretation. Replay starts from the frozen
input, not from an unverified serialized process. A missing ignition fails.

```sh
python -m noogenesis.transition --total 4000 --percent 5 --used 0 --revisit cue.json --records updated.json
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
16 reviews in core and 48 in full. Include the blind unfired sample. Select a smaller cap or skip a window if review time is scarce.

```sh
python -m noogenesis.transition --total 4000 --percent 5 --used 0 --panel full --seed 3 --expectations frozen.json --outcomes outcomes.json
```

Predeclare cycle vs shuffle as the order test. Core lacks a direct control,
so incremental counts are null. Use verified utility at matched cost and review effort.
The beyond_controls fields are overlap diagnostics only, including in full.
They cannot establish novelty or justify increasing the allocation.
An independent held-out replay did not reproduce the order advantage.
The effect of ordering remains unproven.
Treat other contrasts as exploratory. If an advantage disappears under
matched review effort, or workload degrades, do not expand the allocation.
Trace and control counts are diagnostics; high sensitivity can mechanically
increase firing. Do not tune the detector on these seeds and claim validation.

## Synthetic check, transition-v2

Python 3.12, 20 synthetic seeds per diagnostic, 320 attempts per arm.
These are separate simulated windows. Equalized runs set all sensitivities
to 0.9, including the branches. A different branch point can change raw
fork counts. The controls column counts fired pairs not fired by either
direct or random, within each seed. This is not evidence of novelty.

| Arm | Raw | Fired | Fired/raw | Outside controls | Equalized fired/raw |
|---|---:|---:|---:|---:|---:|
| direct | 69 | 13 | 18.8% | 0 | 64/69 |
| random | 265 | 91 | 34.3% | 0 | 154/265 |
| associate | 189 | 42 | 22.2% | 42 | 142/189 |
| diffuse | 243 | 0 | 0% | 0 | 180/243 |
| wake | 227 | 102 | 44.9% | 101 | 166/227 |
| drift | 214 | 122 | 57.0% | 122 | 159/214 |
| alert_wide | 243 | 170 | 70.0% | 169 | 180/243 |
| cycle | 226 | 137 | 60.6% | 136 | 177/226 |
| shuffle | 209 | 122 | 58.4% | 120 | 167/209 |
| fork | 207 | 124 | 59.9% | 123 | 136/199 |
| midpoint | 235 | 176 | 74.9% | 174 | 176/235 |
| delayed | 226 | 127 | 56.2% | 126 | 177/226 |
| random_b (null panel) | 263 | 83 | 31.6% | 83 | not run |

At fixed gain, cycle and delayed differ only in a parameter that has
been overwritten. Their 177/177 equality is an identity, not evidence.
Common candidate ranks now also pair their review samples across all
20 seeds. Compare within block, never as independent arms. Use the
[ratio-of-sums protocol](SERENDIPITY.md#blind-audit-of-missed-opportunities)
when aggregating misses.

No utility labels. The nominal midpoint ranking disappears after gain
equalization. Even independent random_b was outside controls on all 83
firings. Diffuse cannot fire under these constants: bounded peak and rise
give activation at most 0.3 / (1 − exp(−1/3)) < 1.059 < 1.1. High gain
makes crossing easier but does not bypass rearming. No claim of superiority
for any state or ordering. The old aligned arm had mean gain 0.4625 vs
0.71875 for cycle; its former counts cannot identify timing effects.
Do not pool v1 and v2 labels or select settings using these seeds.

```sh
python - <<'PY'
from noogenesis.transition import run, synthetic
from collections import Counter
for panel, equal in [('full',False),('full',True),('null',False)]:
    total = {}
    for seed in range(20):
        block = run(synthetic(seed), total=4000, percent=5, seed=seed,
                    panel=panel, equalize=equal)
        arms = block['arms']
        def fired(name):
            return {k for k,v in arms[name]['offers'].items() if v['gate']=='fired'}
        controls = fired('direct') | fired('random')
        for name, arm in arms.items():
            total.setdefault(name,Counter()).update(
                raw=len(arm['offers']), fired=len(fired(name)),
                outside=len(fired(name)-controls), audit=len(arm['selected']['miss']))
    print(panel,equal)
    for n,c in total.items():
        print(n,*c.values())
PY
```
