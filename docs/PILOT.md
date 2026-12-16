# Manual synthetic review pilot

Research only, linked to issue #5. This wrapper around the replay and
transition experiments accepts synthetic fixtures only. It never invokes
a model, executes a proposed algorithm, schedules work or sends anything.
Reviewers supply the interpretation. No verified discovery is claimed.

## One authorized synthetic window

Use Python 3.10+ on a single POSIX host. Choose a private directory outside
the repository. All operators must use the same local append-only ledger,
same canonical window ID and a host-authorized denominator. Do not use
this example on top of another allocation. Stop on alerts or backlog.
The default share is zero. The ceiling is 5% of pair opportunities, not
CPU or token time. The host enforces actual costs.

```sh
umask 077
python -m noogenesis.pilot start --ledger "$HOME/.exploration.jsonl" \
  --window toy-001 --engine transition --total 4000 --percent 5 > block.json
python -m noogenesis.pilot blind block.json > forms.json
python -m noogenesis.pilot list forms.json --glossary glossary.json > forms.md
```

### Seeds and blinding

Small explicit seeds are not blind. The code is public, so anyone holding
forms can replay seeds and recover the arm and stratum of every form from
its tags (a seed scan of the plumbing run recovered all of them). When
`--seed` is omitted, start draws a seed below 2^63 from the operating
system's cryptographic generator (`secrets`). The seed and `seed_source`
are recorded only in the ledger and the block, which stay with the
evaluator. Blind output contains only id, tags, status and the five
interpretation fields: no seed, window, engine, reservation or fingerprint.

An explicit `--seed` is for synthetic plumbing replays only. Any run that
needs blinding omits the seed. The evaluator alone keeps the seed, block
and ledger. Evaluation reports carry no raw seed, only `seed_digest`
(a SHA-256 digest of the seed), which pool uses to reject reused seeds. The
digest is unkeyed, so it hides random seeds but not small explicit ones. Interpreters do not access the repository checkout, fixtures
or seeds used for the run.

The plumbing count for this branch: transition engine, total 4000,
percent 5, explicit seeds 0–9 in ten windows, 145 blind forms in total.
Those forms are recoverable by seed scan and are plumbing evidence only.

`list` is a read-only view. It accepts forms or a block and prints a
Markdown table of the first eight id characters, tags and status, then a
tag table. With `--glossary` (an approved JSON object mapping tag to text)
each tag is shown next to its meaning; without it only the tags are
listed. It uses no generation slot and never opens the ledger.

Use transition (core panel) for the order comparison. The replay engine
uses the five-arm retrieval experiment instead. Both reserve before
generation under an exclusive file lock and fsync. Failure after reservation
consumes the window. Never erase an entry to retry. Use a new output path
for every window. Keep the block and ledger with the evaluator. Only share
forms and an approved glossary with independent interpreters. The window,
declared budget, usage at start, engine, seed and code fingerprints enter
the reservation digest. Checksums detect accidental edits, not forgery.

The standalone research commands retain their original caller-declared
budget controls. They do not consult this ledger. During a pilot use only
the wrapper to generate blocks. Separate ledgers, hosts or invented IDs
cannot be policed by a local file lock. Blind export, evaluating frozen
forms, pooling, and read-only transition --revisit use no generation slots.

## Interpret before outcome review

Never infer a real-world mechanism from anonymous synthetic tags. For a
plumbing check use clearly marked dummy values or leave forms pending.
Each unique pair gets one blind form. Retain its id and tags. Set status to:

- pending with all five fields null when the form has not been interpreted yet.
- incubating with all five fields null when it was interpreted but no testable
  idea exists yet. Evaluation counts it as complete at that horizon with
  useful=0 (one in the denominator, zero in the numerator). If it is promoted
  to proposed by Day 60 or 90, it is judged normally at that horizon. This
  keeps blocks with held ideas in the pool instead of silently dropping them.
- proposed with each field filled in 1–500 characters: hypothesis, mechanism,
  formalization (formula, algorithm or precise rule), falsifier and
  minimum_check. Keep outputs declarative. Do not execute supplied text.

Freeze the completed forms and expectations before independent checks.
Follow the [expectation and outcome schemas](SERENDIPITY.md). Keep the
artifacts private and cumulative. A verified negative is useful=false.
Do not manufacture a verdict for an unanswered idea. Keep one unique
outcome per ID. A declared useful label is not independent proof.
There is no downstream scoring in this pilot. If a separate trial is
approved, pre-register at most two tests per block, account for every test
in the existing multiplicity ledger and maintain all approval gates.

Trial accounting. A form is not a trial. A proposed idea counts +1 in the
existing multiplicity ledger (the N_eff denominator) at the moment its test
is pre-registered. An idea whose falsifier fires goes back to the dead-end
record with its main cause and a restart condition. Pending and incubating
forms are not entered in the ledger.

```sh
printf '[]\n' > frozen.json
printf '[]\n' > outcomes.json
python -m noogenesis.pilot evaluate block.json forms.json frozen.json outcomes.json --day 30 > day30-001.json
python -m noogenesis.pilot pool day30-001.json
```

Day 30 is primary. Days 60 and 90 are separate delayed snapshots.
Delay is supplied in days, not measured by the CLI. Missing verdicts are
pending forms and verdicts whose delay exceeds the horizon; they remain
pending for earlier horizons. Incubating forms are not missing. Reported review time is capped at 300 seconds
per cell (one arm and stratum: on, miss or off) and 1,800 seconds per block.
The cap is not applied to an arm's deduplicated union of strata. The host must separately enforce
the real clock, including time on unresolved ideas and interpretation.

## Analysis

Pass all frozen reports from one horizon to pool. Use only trusted,
unchanged evaluator reports. Mixed horizons, versions, engines, slot counts,
reused seeds, blocks or windows are rejected. The input unit for resampling
is a window. Repeated underlying ideas across windows need independent
deduplication before any operational claim. Never sum successes across
overlapping arms or strata.

1. Gate audit. Compare on, miss and off (unfiltered random sample) within
   each arm using the minimum common sample count. The off sample overlaps
   the other two. A missing stratum or pending matched verdict excludes that
   block from the matched rates. No independent-sample inference.
   For missed usefulness use all complete stratified samples. Expand each
   count by population / sample size. Divide the pooled missed total by
   the pooled missed plus fired totals. Keep complete zero-yield windows.
   Never average individual block fractions. A zero denominator returns null.
2. Order. Report paired cycle minus shuffle useful fractions per review
   on the unfiltered samples. Require both sides observed. No fork arm.

3. Surprise. Each count also carries surprises = useful and unexpected
   (from the frozen expectation sheet). `matched_surprise_rates` sits next
   to `matched_rates` with the same ratio of sums and block bootstrap. It
   is a companion measure; the primary numerator stays useful.
4. Missing verdicts. For each arm, pool reports `missing_rate` (missing
   verdicts over unique sampled forms, all blocks) and
   `sensitivity_bounds`: the pooled missed fraction when every missing
   verdict is imputed as not useful in missed and useful in fired (lower)
   and the reverse (upper). Empty samples of a non-empty stratum are
   bounded by zero and the full population. Bounds use all blocks, so they
   can exclude the complete-block estimate; that gap is itself a censoring
   signal. If `missing_rate` exceeds `MAX_MISSING` = 0.20, or no estimate
   exists, `conclusion` is `withheld`; otherwise it is `reportable`.
   When review delay is associated with usefulness, a Day 30 missed share
   can flip from a true 75% to 0% (reproduced by the Codex review). Do not
   state a conclusion without the bounds and this flag.

Intervals use 1,000 deterministic whole-block bootstrap replicates.
The interval is null for fewer than two complete blocks or fewer than
950 defined replicates. Inspect exclusions and informative censoring.
A partial set of verdicts can bias results. Ten windows test plumbing only.
Predeclare a fixed 50–100 window target and falsifiers before evaluating
real utility. A pipeline_only=false flag is a count check, never permission
to promote. No automatic adoption. If missed utility matches or exceeds
fired utility at the registered decision point, pause the gate for review.
Expansion requires a separate matched-cost comparison with both direct
and random controls. The core panel cannot demonstrate this on its own.

No real records are accepted. Any future external input path requires
separate authorization, anonymization review and an independent audit.
