# P1: minimal persistent feedback loop (2026-12-11, revised after review)

Follows issue #5 and the review on PR #8.
Code: `noogenesis/interest.py` (state), `noogenesis/feedback.py` (experiment).
Reproduce: `python -m noogenesis.experiments feedback --seeds 20 --json docs/results/p1-feedback-results.json`
(reported seeds 1000–1019; about 15 s on 2 CPU cores).

## What changed after review

- Outcome identity: re-applied outcomes are no-ops; same origin with different content is quarantined; out-of-order events beyond `reorder_window` are quarantined; elapsed time is clamped at 0 (late events cannot amplify weight).
- Evidence authority: `confirmed`/`refuted` require a trusted reporter and an evidence reference, otherwise quarantined.
- Validation of agent id, config (finite positive half-life, caps, bounds), schema, config hash and agent on load.
- Questions are separate objects (id, evidence, status, revisit condition, TTL). A refutation closes only the question it names. Inconclusive results no longer reinforce interest.
- `StateStore`: single-writer lock, state and input cursor committed in one atomic replace plus directory fsync, orphan temp cleanup. Real SIGKILL tests before and after the replace at 4 points each resume to the uninterrupted result; replay after a lagging cursor is fully deduplicated (`tests/test_interest.py`).
- Experiment: outcomes keyed per stimulus (identical for every policy), paired seed differences with bootstrap 95% CI, a no-exploration interest control, a recent-window rate baseline and a discounted-UCB baseline, a drift guard, and three held-out drift patterns (gradual, rare recurring, noisy with flipped/lost/delayed feedback). The session reset control is labelled an oracle and is not a deployable comparator.
- The in-experiment restart is serialization equivalence (state written, discarded and re-read in one process), not a process restart; the process-crash path is the SIGKILL test above.

## Protocol

Development (first round): seeds 0–19, stationary and shifting worlds. Reported: seeds 1000–1019, all five worlds, run once with the parameters fixed in `feedback.py`. The held-out worlds, F/G baselines and the drift guard (3 consecutive refutations) were declared after the first round and not tuned on the reported seeds.

## Results (recall of important stimuli under budget; difference vs A with paired 95% CI)

| policy | stationary | shifting | gradual* | recurring* | noisy* |
|---|---|---|---|---|---|
| A rule | 0.433 | 0.427 | 0.425 | 0.438 | 0.433 |
| B +random slot | −0.059 [−0.071, −0.049] | −0.060 | −0.046 | −0.062 | −0.059 |
| C persistent interest +slot | +0.053 [0.038, 0.068] | −0.031 [−0.044, −0.019] | +0.041 | −0.007 [−0.021, 0.007] | −0.001 [−0.021, 0.019] |
| C without slot | +0.127 [0.109, 0.146] | +0.038 [0.028, 0.048] | +0.108 | +0.069 | +0.090 |
| C + drift guard | +0.019 | −0.023 | +0.022 | −0.018 | −0.025 |
| F recent-window rate | +0.082 | −0.040 | +0.045 | +0.021 | +0.003 |
| G discounted UCB | **+0.139** [0.126, 0.153] | +0.035 [0.026, 0.045] | +0.103 | **+0.085** | +0.066 |
| D reset (oracle control) | −0.011 | −0.004 | −0.003 | −0.012 | −0.055 |

`*` held-out drift patterns. Full table with precision, stale-budget share and all CIs: `p1-feedback-results.json`.

Budget spent on topics that just stopped being fruitful (shifting world): A 0.118, C 0.173, C+guard 0.150, C without slot 0.184, G 0.175, D 0.104.

## Reading

1. **The random exploration slot is the largest single cost.** It loses about 0.06 recall everywhere. The first-round finding that "persistence hurts when the world shifts" was partly this slot: without it, the same interest state beats the rule in all five worlds.
2. **The interest state does not beat a standard baseline.** Discounted UCB matches or exceeds it (better in stationary and recurring, worse in noisy, within about 0.02 elsewhere). There is no evidence here for the interest mechanism beyond what an ordinary discounted bandit gives.
3. **Persistence still matters:** C beats the oracle reset in stationary, gradual and noisy worlds and is about level in shifting and recurring.
4. **The pre-declared drift guard failed.** It lowered recall in four of five worlds (CI excludes 0 in each of those four; `C_guard_minus_C_recall` in the JSON) and was level in the shifting world. It did cut stale budget (shifting 0.173→0.150, recurring 0.095→0.078, gradual 0.049→0.037), but at that recall cost. At these base rates, even fruitful topics are refuted in roughly half of examinations, so three refutations in a row are common. A guard needs a rate comparison (as the window and UCB baselines do implicitly), not a streak. Not retuned on these seeds.
5. Remembered interest still costs more stale budget than the rule after abrupt shifts (0.17–0.18 vs 0.12). No tested policy removed this without giving up the gains.

Caveats: one author wrote the worlds and the policies; mock processor; synthetic topics. These results describe this fixture only.

## Next

- Use discounted UCB as the default baseline for any interest or "curiosity" mechanism; a new mechanism must beat it under matched budget.
- Offline candidate generation over unresolved questions, contradictions and prior failures (review item 5): deterministic tick/idle budget, compared with fixed periodic review, random retrieval and no generation; proposal count reported separately from verified utility.
