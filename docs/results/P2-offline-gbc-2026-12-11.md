# P2: offline endogenous scheduling of stored items (GBC), v2 (2026-12-11)

Follows the review on PR #9. Code: `noogenesis/gbc.py`.
Reproduce: `python -m noogenesis.experiments gbc --seeds 20 --json docs/results/p2-gbc-results.json` (seeds 1000–1019, about 10 s).

## Scope

Endogenous **scheduling**: on idle ticks with a fixed budget, choose which stored item (stale question, contradiction pair, failed hypothesis with a revisit condition) to propose for re-examination. It does not generate new hypotheses or relations, and never executes anything.

## What changed after review

- Typed identity: explicit item `id` and `revision`; identical re-add = duplicate, higher revision replaces, otherwise conflict. Lexically similar texts under different ids are counted, never merged; normalisation keeps punctuation such as `-`, `<`, `>`.
- Attempts: each proposal is an attempt with a unique id, bound to item and memory revision, carrying the test specification and evidence refs. One idempotent result API with terminal states: completed, not_useful, late (after expiry, never counts), superseded (item resolved or revised while pending), expired; duplicates, conflicts and unknown attempts are reported.
- Shared lifecycle for every generator: suppression, one pending attempt per item, cooldown, per-item attempt cap, back-pressure. Strict config validation (`ttl ≥ 1`, cap ≥ 1, ints only), bounds on memory, evidence refs, suppression and retained attempts.
- Durable run: memory, ledger, pending deliveries, stats and tick committed atomically once per tick under a single-writer lock, bound to the run (generator, seed, history, config). Real SIGKILL before/after the replace at 4 ticks, for 3 generators, resumes to the uninterrupted result (for `gbc_indexed` the scan-dependent diagnostics may differ after the index is rebuilt; decisions do not).
- Fair comparison: equal proposal ceiling and the same lifecycle for all; an eligibility-only ablation (`eligible_random`); a due-time index (`gbc_indexed`) verified to make identical selections; a drain window so nothing is outstanding at the end; coverage counts only opportunities that open before the horizon; measured items scanned per tick and CPU time.
- Histories: `replay` (prerecorded observations revealed as the clock passes them), `frozen` (all evidence before the start; nothing new), `large` (600 items, 25% of the opportunity rate, 30% misleading conditions). All parameters fixed before the first run on these seeds.

## Results (20 histories, 100 ticks + drain)

| condition | generator | proposed | completed | precision | coverage | scanned/tick | CPU ms/run |
|---|---|---|---|---|---|---|---|
| replay_k2 | periodic | 132.4 | 31.55 | 0.24 | 0.929 | 11.7 | 5.8 |
| replay_k2 | random | 134.1 | 30.9 | 0.232 | 0.911 | 13.0 | 8.2 |
| replay_k2 | priority | 129.4 | 28.8 | 0.224 | 0.848 | 23.7 | 7.7 |
| replay_k2 | eligible_random | 104.9 | 33.1 | 0.319 | 0.975 | 35.7 | 8.1 |
| replay_k2 | gbc | 104.7 | 33.15 | 0.32 | 0.976 | 35.8 | 6.5 |
| replay_k2 | gbc_indexed | 104.7 | 33.15 | 0.32 | 0.976 | 6.6 | 4.8 |
| replay_k1 | periodic | 100.0 | 32.25 | 0.323 | 0.948 | 1.0 | 3.7 |
| replay_k1 | random | 100.0 | 31.2 | 0.312 | 0.917 | 1.3 | 5.4 |
| replay_k1 | priority | 100.0 | 29.6 | 0.296 | 0.866 | 12.7 | 6.4 |
| replay_k1 | eligible_random | 96.5 | 32.5 | 0.339 | 0.956 | 40.7 | 10.4 |
| replay_k1 | gbc | 94.2 | 32.35 | 0.346 | 0.952 | 42.3 | 8.8 |
| replay_k1 | gbc_indexed | 94.2 | 32.35 | 0.346 | 0.952 | 15.6 | 7.7 |
| frozen_k2 | periodic | 133.6 | 30.15 | 0.228 | 0.954 | 12.0 | 7.8 |
| frozen_k2 | random | 135.3 | 29.7 | 0.222 | 0.937 | 13.1 | 10.8 |
| frozen_k2 | priority | 131.2 | 27.4 | 0.212 | 0.866 | 24.3 | 9.7 |
| frozen_k2 | eligible_random | 101.4 | 31.3 | 0.314 | 0.989 | 35.9 | 10.2 |
| frozen_k2 | gbc | 101.2 | 31.35 | 0.315 | 0.99 | 35.9 | 9.4 |
| frozen_k2 | gbc_indexed | 101.2 | 31.35 | 0.315 | 0.99 | 5.8 | 7.3 |
| large_k2 | periodic | 200.0 | 22.4 | 0.112 | 0.293 | 2.0 | 23.8 |
| large_k2 | random | 200.0 | 16.5 | 0.083 | 0.219 | 2.1 | 40.7 |
| large_k2 | priority | 200.0 | 9.6 | 0.048 | 0.125 | 34.7 | 38.6 |
| large_k2 | eligible_random | 200.0 | 19.35 | 0.097 | 0.255 | 590.3 | 47.8 |
| large_k2 | gbc | 200.0 | 9.6 | 0.048 | 0.125 | 595.1 | 44.7 |
| large_k2 | gbc_indexed | 200.0 | 9.6 | 0.048 | 0.125 | 384.3 | 70.7 |

GBC minus baseline, completed tests (paired, 95% CI):

| condition | − periodic | − random | − priority | − eligible_random |
|---|---|---|---|---|
| replay_k2 | +1.6 [+0.75, +2.4] | +2.25 [+1.2, +3.2] | +4.35 [+3.35, +5.35] | +0.05 [+0.0, +0.15] |
| replay_k1 | +0.1 [-0.8, +1.05] | +1.15 [+0.5, +1.75] | +2.75 [+1.5, +4.0] | -0.15 [-0.5, +0.2] |
| frozen_k2 | +1.2 [+0.7, +1.75] | +1.65 [+1.1, +2.25] | +3.95 [+3.3, +4.7] | +0.05 [+0.0, +0.15] |
| large_k2 | -12.8 [-14.05, -11.45] | -6.9 [-9.25, -4.75] | +0.0 [+0.0, +0.0] | -9.75 [-12.15, -7.35] |

## Reading

1. **With the same lifecycle for everyone, GBC does better than periodic review on small memories at k=2** (+1.6 replay, +1.2 frozen) and is level at k=1. In v1 periodic review looked better because it was allowed to repeat items without cooldown.
2. **The gain comes from the eligibility filter, not the ordering.** Random choice among eligible items (`eligible_random`) is level with GBC in every small condition.
3. **On the large, sparse, misleading memory GBC is the worst generator** (9.6 completed vs 22.4 for periodic review). Its fixed kind priority puts always-eligible contradictions first, and most of them lead nowhere, so it behaves exactly like the static priority queue. Even eligibility-only random (19.4) stays below periodic review. When visible revisit conditions are often misleading, they do not help.
4. **The index is not automatically cheaper.** It makes the same decisions and scans far less on small memories (6.6 vs 35.8 items per tick), but on the large memory always-due contradictions churn the heap (384 vs 595 scans) and CPU time is higher.
5. Fixture caveat: one author wrote the histories, generators and adjudicator (separate in code, not independent validation).

## Next

- Replace the fixed kind priority with one learned from verified outcomes (e.g. a discounted per-kind or per-topic success rate, the P1 baseline), and re-run the large history.
- Genuine recombination: generate a new falsifiable candidate from pairs of typed items (evidence refs, alternative explanation, proposed test), compared with retrieval-only, a simple pairwise rule and periodic review at matched compute and adjudication.
