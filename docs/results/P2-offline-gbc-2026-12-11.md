# P2: offline endogenous scheduling of stored items (GBC), v3 (2026-12-11)

Follows the reviews on PR #9 and #10. Code: `noogenesis/gbc.py`.
Reproduce: `python -m noogenesis.experiments gbc --seeds 20 --json docs/results/p2-gbc-results.json` (seeds 1000–1019, about 60 s on 2 cores).

## Scope and status

Endogenous **scheduling** of stored items (stale questions, contradiction pairs, failed hypotheses with revisit conditions): which one to propose for re-examination on an idle tick. It does not generate new hypotheses, executes nothing, and is **not host-ready**: `run_durable` is a synthetic transaction for crash tests, not host delivery or an outbox; result authentication is a reporter allowlist, not an authenticated adapter.

## What changed after the PR #10 review

- Revision policy: a higher revision reopens an item (old resolution kept as a tombstone), restarts its per-revision cap and cooldown, and supersedes a pending attempt on the old revision. Suppression is by id and survives revisions; suppressing cancels a pending attempt. Attempt ids `<run>:<item>:r<rev>:a<n>` are never reused; only the item revision binds an attempt (other memory changes do not invalidate it).
- Results only as `VerifiedResult`: allowlisted reporter, non-empty evidence, run namespace, causal bounds (after the proposal, not after "now"). Useful does not imply resolved (`resolves_item`). Conflicting duplicates, including late ones, are reported; trimmed ids report `unknown_after_retention`.
- `gbc_indexed` is marked experimental. It rebuilds when memory or suppression changes, consumes evidence by watermark (so k=0, back-pressure or skipped ticks cannot lose evidence), and compacts its heap. It is tested equal to the full scan under dynamic inserts, revisions, suppression toggles, skipped ticks and back-pressure (12 random scenarios) and on fixtures, which is not a general proof.
- Run state is validated for shape, types, bounds and cross-field consistency (pending references, attempt id ↔ item/revision, queue ↔ pending attempts, tick ↔ next_tick, fixture version, run binding), validated again before every commit, and size-capped. A missing state is an error unless `create=True`. 12 adversarial state mutations fail closed.
- Research: factorial fixture (size 60/600 × opportunity prevalence 1.0/0.25 × misleading conditions 0/0.3; cells share the same items and evidence per seed), an adaptive selector (discounted per-kind success, optimistic cold start, γ 0.98) with and without eligibility and with a bounded audit sample, periodic review in hashed order (id order groups items by kind in this fixture), starvation by kind, scan/work/CPU and peak memory. All fixed before the first run on these seeds.

## Results: useful tests found (mean of 20 paired histories, 100 ticks + drain, k=2 unless noted)

| condition | periodic | periodic_hashed | random | priority | eligible_random | gbc | adaptive_only | adaptive | adaptive_audit |
|---|---|---|---|---|---|---|---|---|---|
| replay_k2 | 30.4 | 31.15 | 30.1 | 26.9 | 32.3 | 32.35 | 29.75 | 32.35 | 32.4 |
| replay_k1 | 31.05 | 31.3 | 30.8 | 27.7 | 31.75 | 30.75 | 29.2 | 31.7 | 31.55 |
| frozen_k2 | 30.05 | 30.35 | 30.0 | 27.05 | 31.1 | 31.1 | 28.65 | 31.1 | 31.1 |
| small-p1.0-m0.0_k2 | 30.4 | 31.15 | 30.1 | 26.9 | 32.3 | 32.35 | 29.75 | 32.35 | 32.4 |
| small-p1.0-m0.3_k2 | 22.9 | 22.8 | 22.35 | 20.55 | 22.8 | 22.75 | 21.8 | 22.75 | 22.95 |
| small-p0.25-m0.0_k2 | 9.25 | 9.0 | 8.35 | 8.45 | 8.7 | 8.9 | 8.35 | 8.75 | 8.7 |
| small-p0.25-m0.3_k2 | 7.3 | 7.25 | 7.0 | 6.7 | 6.6 | 6.45 | 6.65 | 6.45 | 6.7 |
| large-p1.0-m0.0_k2 | 107.45 | 88.25 | 81.1 | 69.0 | 103.05 | 69.0 | 62.65 | 71.4 | 72.2 |
| large-p1.0-m0.3_k2 | 78.5 | 64.4 | 59.0 | 41.75 | 74.8 | 41.75 | 41.05 | 47.9 | 46.3 |
| large-p0.25-m0.0_k2 | 30.0 | 24.45 | 21.9 | 12.0 | 25.55 | 12.0 | 12.3 | 13.45 | 13.6 |
| large-p0.25-m0.3_k2 | 23.5 | 19.0 | 16.5 | 7.9 | 19.25 | 7.9 | 9.05 | 11.2 | 11.0 |

Paired differences (95% CI):

| condition | gbc − periodic (hashed) | adaptive − periodic (hashed) | adaptive − gbc | adaptive − eligible_random |
|---|---|---|---|---|
| replay_k2 | +1.2 [+0.45, +2.0] | +1.2 [+0.45, +2.0] | +0.0 [+0.0, +0.0] | +0.05 [+0.0, +0.15] |
| replay_k1 | -0.55 [-1.5, +0.35] | +0.4 [-0.35, +1.15] | +0.95 [+0.45, +1.55] | -0.05 [-0.5, +0.4] |
| frozen_k2 | +0.75 [+0.4, +1.15] | +0.75 [+0.4, +1.15] | +0.0 [+0.0, +0.0] | +0.0 [+0.0, +0.0] |
| small-p1.0-m0.0_k2 | +1.2 [+0.45, +2.0] | +1.2 [+0.45, +2.0] | +0.0 [+0.0, +0.0] | +0.05 [+0.0, +0.15] |
| small-p1.0-m0.3_k2 | -0.05 [-0.7, +0.55] | -0.05 [-0.55, +0.5] | +0.0 [-0.2, +0.25] | -0.05 [-0.2, +0.1] |
| small-p0.25-m0.0_k2 | -0.1 [-0.4, +0.25] | -0.25 [-0.5, +0.0] | -0.15 [-0.3, +0.0] | +0.05 [+0.0, +0.15] |
| small-p0.25-m0.3_k2 | -0.8 [-1.55, -0.2] | -0.8 [-1.45, -0.3] | +0.0 [-0.2, +0.2] | -0.15 [-0.35, +0.05] |
| large-p1.0-m0.0_k2 | -19.25 [-23.0, -15.4] | -16.85 [-20.65, -13.05] | +2.4 [-1.95, +6.6] | -31.65 [-35.25, -27.85] |
| large-p1.0-m0.3_k2 | -22.65 [-26.15, -19.2] | -16.5 [-19.6, -13.75] | +6.15 [+2.65, +9.5] | -26.9 [-29.85, -23.9] |
| large-p0.25-m0.0_k2 | -12.45 [-14.55, -10.4] | -11.0 [-12.75, -9.15] | +1.45 [-0.1, +3.15] | -12.1 [-14.7, -9.7] |
| large-p0.25-m0.3_k2 | -11.1 [-13.05, -9.25] | -7.8 [-9.85, -5.7] | +3.3 [+1.45, +5.15] | -8.05 [-10.2, -6.05] |

Cost and starvation on the large, sparse, misleading cell (`large-p0.25-m0.3`):

| generator | scanned/tick | work/tick | CPU ms/run | peak KiB (one run) | starved: question / contradiction / failed |
|---|---|---|---|---|---|
| periodic | 2.0 | 715.0 | 26.1 | 758.7 | 1.0 / 0.053 / 0.711 |
| periodic_hashed | 2.0 | 715.0 | 70.4 | 827.5 | 0.626 / 0.665 / 0.682 |
| random | 2.1 | 715.0 | 53.9 | 760.5 | 0.691 / 0.711 / 0.71 |
| priority | 34.9 | 715.0 | 39.6 | 746.5 | 1.0 / 0.482 / 1.0 |
| eligible_random | 590.8 | 1305.8 | 52.3 | 760.9 | 0.755 / 0.579 / 0.746 |
| gbc | 596.0 | 1311.0 | 49.0 | 744.8 | 1.0 / 0.482 / 1.0 |
| adaptive_only | 12.6 | 715.0 | 42.9 | 763.3 | 0.867 / 0.86 / 0.859 |
| adaptive | 594.2 | 1309.2 | 56.8 | 757.4 | 0.851 / 0.872 / 0.81 |
| adaptive_audit | 594.5 | 1309.5 | 54.6 | 758.9 | 0.849 / 0.842 / 0.818 |

Index on small memories: gbc 36.5 vs gbc_indexed 8.0 items scanned per tick (work 175.2 vs 98.7; CPU 9.6 vs 9.6 ms); identical decisions in every small cell.

## Reading

1. **Small memories:** eligibility helps a little when conditions are reliable (gbc − periodic +1.2 [0.45, 2.0] in replay). It stops helping once opportunities are sparse or conditions misleading, and there periodic review is slightly ahead.
2. **Large memories:** every eligibility-ordered selector loses clearly to plain periodic review, in all four large cells, including the reliable cell (no sparsity, no misleading). This is not only a misleading-condition effect: with 600 items and 200 proposals, contradictions are always eligible and crowd out the rest, while a review schedule spreads the budget.
3. **Learning the order from outcomes helps but not enough:** adaptive beats fixed priority on large memories (e.g. +6.15 [2.65, 9.5] on large-p1.0-m0.3) but stays far below periodic review and below eligibility-only random. Per-kind learning is too coarse to undo the crowding. The audit sample changes little.
4. Periodic review in id order scores higher than in hashed order on large memories only because ids group items by kind here; the hashed order is the fair coverage baseline.
5. Costs are small at these sizes (tens of ms per run, under 1 MiB). The eligibility scan does about twice the work of periodic review on the large memory.
6. Fixture caveat: one author wrote histories, selectors and adjudicator. Independently authored held-out fixtures are still missing.

## Decision

Further work on scheduling stops here, following the review. Periodic review stays the default baseline. Outcome feedback should go into a shared selection state later (P1 interest state / discounted UCB contract) rather than more scheduler variants. Next is P3: genuine recombination.
