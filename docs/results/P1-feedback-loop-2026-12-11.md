# P1: minimal persistent feedback loop (2026-12-11, revised after two reviews)

Follows issue #5 and the reviews on PR #8.
Code: `noogenesis/interest.py` (state), `noogenesis/feedback.py` (experiment).
Reproduce: `python -m noogenesis.experiments feedback --seeds 20 --json docs/results/p1-feedback-results.json`
(reported seeds 1000–1019; about 20 s on 2 CPU cores).

## Status of the state module

Implemented and tested offline; **not ready for live ingestion or host integration**. What it does:

- Outcome identity is the full SHA-256 of the canonical origin `(source, id)`; one origin carries one immutable outcome (a revised finding needs a new origin). Duplicates are no-ops, conflicts and events older than `reorder_window` are quarantined, elapsed time is never negative.
- `apply` is atomic: every refusal, including a full identity ledger (`CapacityError`), is decided before any mutation.
- `confirmed`/`refuted` require a reporter on an explicit allowlist (empty = nobody trusted) and an evidence reference. The reporter is a string, not an authenticated identity; a host needs an authenticating, provenance-checking adapter in front.
- Questions exist only when an outcome names them, are bound to one topic, close only on their own refutation (earliest wins), and their final state does not depend on arrival order. Expiry is derived on read (reads never mutate); capacity eviction is recorded. Inconclusive results and task proposals add no interest.
- Load validates version, keys, types, nested fields, finite timestamps, bounds, size and config hash; `StateStore.commit` refuses a state for another agent or config.
- `replay_log` is a finite offline replay of an append-only log: state and input binding (line cursor, byte offset, SHA-256 of the consumed prefix) are committed together; a truncated or replaced log is refused, a torn last line is not consumed. Real SIGKILL before/after the replace at 4 points resumes to the uninterrupted result. It is not an outbox transaction.
- Declared limits: the question table is a bounded cache (eviction drops a refuted tombstone, so order independence holds only without eviction); topic weights depend on arrival order for late evidence; replay is for bounded offline inputs.
- The in-experiment restart is serialization equivalence (state written, discarded and re-read in one process), not a process restart.

## Protocol

Development (first round): seeds 0–19, stationary and shifting worlds. Reported: seeds 1000–1019, run with the parameters fixed in `feedback.py`. Gradual, recurring and noisy worlds, the F/G baselines and the streak guard were declared after round 1; censored and costly worlds after round 2. None were tuned on the reported seeds. Outcomes are keyed per stimulus (identical for every policy that examines it); differences are paired by seed with bootstrap 95% CIs.

## Results: recall of important stimuli; difference vs A with paired 95% CI

| policy | stationary | shifting | gradual* | recurring* | noisy* | censored* | costly* |
|---|---|---|---|---|---|---|---|
| A rule | 0.433 | 0.427 | 0.425 | 0.438 | 0.433 | 0.433 | 0.450 |
| B +random slot | -0.059 [-0.071, -0.049] | -0.060 [-0.070, -0.050] | -0.046 [-0.055, -0.037] | -0.062 [-0.076, -0.050] | -0.059 [-0.071, -0.049] | -0.059 [-0.071, -0.049] | -0.016 [-0.026, -0.007] |
| C persistent interest +slot | +0.053 [+0.038, +0.068] | -0.031 [-0.044, -0.019] | +0.041 [+0.022, +0.059] | -0.007 [-0.021, +0.007] | -0.001 [-0.021, +0.019] | +0.011 [-0.004, +0.026] | +0.102 [+0.083, +0.122] |
| C without slot | +0.127 [+0.109, +0.146] | +0.038 [+0.028, +0.048] | +0.108 [+0.094, +0.123] | +0.069 [+0.056, +0.083] | +0.090 [+0.076, +0.105] | +0.086 [+0.070, +0.102] | +0.115 [+0.099, +0.130] |
| C + streak guard | +0.019 [+0.005, +0.033] | -0.023 [-0.035, -0.010] | +0.022 [+0.006, +0.037] | -0.018 [-0.031, -0.005] | -0.025 [-0.041, -0.010] | +0.007 [-0.007, +0.022] | +0.067 [+0.051, +0.082] |
| F recent-window rate | +0.082 [+0.069, +0.095] | -0.040 [-0.053, -0.027] | +0.045 [+0.031, +0.058] | +0.021 [+0.007, +0.035] | +0.003 [-0.012, +0.017] | +0.050 [+0.038, +0.063] | +0.122 [+0.108, +0.137] |
| G discounted UCB | +0.139 [+0.126, +0.153] | +0.035 [+0.026, +0.045] | +0.103 [+0.088, +0.118] | +0.085 [+0.072, +0.097] | +0.066 [+0.053, +0.081] | +0.093 [+0.077, +0.111] | +0.141 [+0.128, +0.155] |
| D reset (oracle control) | -0.011 [-0.022, +0.000] | -0.004 [-0.017, +0.009] | -0.003 [-0.017, +0.011] | -0.012 [-0.026, +0.002] | -0.055 [-0.064, -0.045] | -0.045 [-0.055, -0.035] | +0.038 [+0.025, +0.051] |

| paired difference | stationary | shifting | gradual | recurring | noisy | censored | costly |
|---|---|---|---|---|---|---|---|
| C without slot − G | -0.013 [-0.026, +0.000] | +0.003 [-0.007, +0.011] | +0.005 [-0.007, +0.017] | -0.016 [-0.031, -0.001] | +0.024 [+0.008, +0.040] | -0.007 [-0.020, +0.005] | -0.026 [-0.039, -0.012] |
| C + guard − C | -0.034 [-0.046, -0.022] | +0.008 [-0.002, +0.018] | -0.019 [-0.034, -0.004] | -0.011 [-0.021, -0.001] | -0.024 [-0.037, -0.010] | -0.004 [-0.007, -0.001] | -0.035 [-0.045, -0.025] |

`*` held-out patterns. Precision, stale-budget share and the remaining CIs: `p1-feedback-results.json`.

## Reading

1. **The random exploration slot is the largest single cost** (about −0.06 recall where the budget is 3 items). Without it, the interest state beats the rule in every world.
2. **The interest state is not better than discounted UCB.** Paired, UCB is ahead in recurring and costly and level elsewhere, except noisy feedback, where the interest state is ahead by about 0.02. Keep UCB as the baseline; this is not evidence of better cognition.
3. **Persistence matters where the world is stable:** C beats the oracle reset in five worlds, is level in recurring and worse in shifting (0.395 vs 0.423, where the reset is told when the world changes).
4. **The pre-declared streak guard failed** (negative result kept): it lowered recall in most worlds because fruitful topics are refuted about half the time at these base rates. It did reduce stale budget after shifts. Not retuned.
5. After abrupt shifts, remembered interest still spends more budget on topics that stopped being fruitful (0.17–0.18 vs 0.12 for the rule).

Caveats: one author wrote the worlds and the policies; mock processor; synthetic topics. These results describe this fixture only.

## Next

- Offline endogenous candidate generation (separate PR): typed unresolved questions, contradictions and failed hypotheses; deterministic idle ticks; compared with no generation, periodic review, random retrieval and a priority queue at equal cost.
