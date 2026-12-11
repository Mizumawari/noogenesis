# P2: offline endogenous candidate generation (GBC), first bounded version (2026-12-11)

Follows the review on PR #8 (item 5) and issue #5. Code: `noogenesis/gbc.py`.
Reproduce: `python -m noogenesis.experiments gbc --seeds 20 --json docs/results/p2-gbc-results.json` (seeds 1000–1019, a few seconds).

## What it is

Scope: endogenous **scheduling** of already stored items, not generation of new hypotheses. The history is a causal replay of prerecorded observations. Restart from the ledger is serialization equivalence of the ledger only (queue, memory and stats stay in memory). Review items for the next round are listed on PR #9.

With no external stimulus, on deterministic idle ticks with a fixed budget of `k` proposals per tick, a generator reads typed memory and proposes **candidate tasks only**. It does not execute them, call tools or change permissions.

- Memory items: unresolved questions (revisit when no evidence for `stale_after` ticks), contradiction pairs (two evidence refs), and failed hypotheses (revisit after `after_tick`, optionally only after new evidence on the topic). Items are deduplicated on insert by a semantic key (kind, topic, normalised text); 1,000 variant inserts collapse to one.
- Ledger (durable, atomic save): per key first/last tick, proposal count, status (pending, expired, adjudicated), cooldown, per-key proposal cap, suppression list, back-pressure on pending candidates, and reason-code counters. A run restarted from the ledger every 7 ticks equals the uninterrupted run.
- Candidates carry a reason code (`revisit_condition_met`, `contradiction_unresolved`, `question_stale`, or the baseline's own code), an expiry tick and provenance (item key and evidence refs).
- Baselines at the same budget: no generation, periodic review (round-robin), random retrieval, and a static priority queue (contradictions, then failed hypotheses, then questions; with cooldown).
- Judging: an independent adjudicator with hidden ground truth the generators never see decides, 3 ticks after the proposal, whether it was an actionable test not already completed. A useful candidate completes the test and resolves the item (the same feedback for every generator); output volume is not a metric.

## Results (20 histories, 100 idle ticks; GBC minus baseline, paired, 95% CI)

| k per tick | generator | proposed | useful tests | precision | coverage of opportunities |
|---|---|---|---|---|---|
| 2 | periodic | 200 | 32.1 | 0.160 | 0.997 |
| 2 | random | 200 | 30.8 | 0.154 | 0.954 |
| 2 | priority | 132 | 27.0 | 0.207 | 0.839 |
| 2 | **GBC** | 107 | 31.6 | **0.303** | 0.981 |
| 1 | periodic | 100 | **30.3** | 0.303 | 0.938 |
| 1 | random | 100 | 25.4 | 0.254 | 0.780 |
| 1 | priority | 100 | 25.9 | 0.259 | 0.799 |
| 1 | **GBC** | 95 | 29.5 | 0.315 | 0.909 |

- GBC − periodic, useful: k=2 −0.5 [−1.0, −0.15]; k=1 −0.85 [−1.65, +0.05]. Precision: k=2 +0.143 [0.118, 0.171]; k=1 +0.012 [−0.001, 0.027].
- GBC − random, useful: k=2 +0.75 [0.0, 1.45]; k=1 +4.1 [2.95, 5.3].
- GBC − priority, useful: k=2 +4.55 [3.7, 5.4]; k=1 +3.55 [2.5, 4.8].

## Reading

1. **GBC does not find more useful tests than plain periodic review.** It is level or slightly behind at both budgets.
2. Its advantage is cost: at k=2 it needs about half the proposals for the same number of useful tests (precision 0.30 vs 0.16). At the tight budget (k=1) that advantage almost disappears.
3. It beats random retrieval and the static priority queue at the tight budget.
4. **The fixture favours GBC by construction**: its eligibility rules read the same revisit conditions the hidden truth was generated from. Even so, it only matches periodic review. With a small memory (60 items) and 100 ticks, simply walking the list covers nearly everything. This fixture cannot show that endogenous generation finds opportunities a review schedule misses.

Both budgets and all generator parameters were fixed before the first run on these seeds. One author wrote the fixture, the generators and the adjudicator.

## Next

- A fixture where the memory is much larger than the review budget, and where the useful items are not marked by the visible revisit conditions (independent fixture author preferred).
- Opt-in shadow host adapter using the same contract (memory snapshot in, candidates out, adjudication from the host's own verified outcomes), without execution.
