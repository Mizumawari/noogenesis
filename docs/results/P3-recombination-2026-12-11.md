# P3: offline recombination into new falsifiable hypotheses (2026-12-11)

Follows the review on PR #10 (research item 3) and issue #5. Code: `noogenesis/hypotheses.py`.
Reproduce: `python -m noogenesis.experiments p3 --seeds 20 --json docs/results/p3-recombination-results.json` (seeds 2000–2019, a few seconds).

## What it is

Two or more stored evidence items are combined into a **new** typed claim that is not in memory. Each candidate carries an alternative explanation, a discriminating test, provenance (the evidence ids) and an explicit confidence. No model is used and nothing is executed.

- Memory: signed relations `a → b` observed in one of three contexts (with source and strength; some are distractors), failed hypotheses (an effect tested and absent in one context), and contradictions (the same relation with opposite signs in two contexts).
- Templates (`bounded`): **chain** (`a→b`, `b→c` in the same context ⇒ `a→c` with the product sign; alternative: common cause; test: hold `b` fixed), **rescue** (a failed `a→c` in X plus a chain in Y ⇒ effect in Y only; test with X as control), **moderation** (a contradiction ⇒ the sign depends on context; test both contexts with one protocol). Filters: same context, no cycles, nothing already in memory, no known failure in its own context, no repeat across ticks (durable ledger), ranked by confidence (strengths, independent sources).
- Baselines at the same budget (k=2 candidates and 20 examined applications/pairs per tick, 20 ticks): `none`; `retrieval` (re-proposes stored observations); `pairwise` (any two observations sharing a variable ⇒ a relation between the other endpoints, no context or direction check, no dedup).
- Conditions: `base`; `sparse` (fewer edges); `distractors` (30% wrong or spurious observations); `incompatible` (each source variable observed in one context only, so most chains cross contexts); `no_valid` (sources→sinks only: nothing new can be inferred). Every condition is a frozen history (no new evidence during the run).
- Adjudication: a hidden signed graph per context (separate in code, same author). Useful = new and true; `false` = new but wrong; `not_new` = already in memory or already proposed. Confidence is scored with the Brier score. `opportunities` = new true claims reachable by the three templates.
- Protocol: seeds 1000–1019 were used once during development. The first world (15 variables) gave about 4 opportunities, so the world was enlarged to 30 variables and the budgets were set, before the first run on the reporting seeds 2000–2019.

## Results (20 worlds per condition, means)

| condition | opportunities | generator | proposed | useful | false | not new | precision | Brier | examined |
|---|---|---|---|---|---|---|---|---|---|
| base | 18.1 | retrieval | 40.0 | 0.0 | 0.0 | 40.0 | 0.0 | 0.25 | 400.0 |
| base | 18.1 | pairwise | 38.1 | 3.55 | 24.6 | 10.0 | 0.093 | 0.25 | 400.0 |
| base | 18.1 | bounded | 23.1 | 17.55 | 5.55 | 0.0 | 0.768 | 0.274 | 33.0 |
| sparse | 3.9 | retrieval | 40.0 | 0.0 | 0.0 | 40.0 | 0.0 | 0.25 | 400.0 |
| sparse | 3.9 | pairwise | 37.5 | 2.95 | 18.35 | 16.2 | 0.077 | 0.25 | 400.0 |
| sparse | 3.9 | bounded | 4.6 | 3.85 | 0.75 | 0.0 | 0.859 | 0.277 | 8.2 |
| distractors | 13.0 | retrieval | 40.0 | 0.0 | 0.0 | 40.0 | 0.0 | 0.25 | 400.0 |
| distractors | 13.0 | pairwise | 39.0 | 1.8 | 30.1 | 7.05 | 0.046 | 0.25 | 400.0 |
| distractors | 13.0 | bounded | 32.5 | 11.45 | 21.1 | 0.0 | 0.351 | 0.252 | 50.7 |
| incompatible | 1.6 | retrieval | 40.0 | 0.0 | 0.0 | 40.0 | 0.0 | 0.25 | 400.0 |
| incompatible | 1.6 | pairwise | 38.4 | 2.15 | 19.15 | 17.05 | 0.057 | 0.25 | 400.0 |
| incompatible | 1.6 | bounded | 2.2 | 1.65 | 0.55 | 0.0 | 0.65 | 0.274 | 2.2 |
| no_valid | 0.0 | retrieval | 40.0 | 0.0 | 0.0 | 40.0 | 0.0 | 0.25 | 400.0 |
| no_valid | 0.0 | pairwise | 3.9 | 0.0 | 2.45 | 1.4 | 0.0 | 0.25 | 400.0 |
| no_valid | 0.0 | bounded | 0.3 | 0.0 | 0.3 | 0.0 | 0.0 | 0.208 | 1.8 |

`none` proposes nothing in every condition.

Bounded minus pairwise (paired, 95% CI):

| condition | useful | false |
|---|---|---|
| base | +14.0 [+10.85, +17.4] | -19.05 [-22.15, -16.0] |
| sparse | +0.9 [+0.15, +1.7] | -17.6 [-20.5, -14.35] |
| distractors | +9.65 [+7.75, +11.9] | -9.0 [-12.7, -5.4] |
| incompatible | -0.5 [-1.4, +0.5] | -18.6 [-22.6, -14.75] |
| no_valid | +0.0 [+0.0, +0.0] | -2.15 [-2.7, -1.65] |

## Reading

1. **Recombination with context and dedup checks produces new true claims; resurfacing does not.** Retrieval is never new. In `base` the bounded templates find nearly every reachable opportunity (17.6 of 18.1) with precision 0.77, while the co-occurrence rule finds 3.6 useful among 25 false.
2. **Distractors hurt but do not erase the gap.** With 30% bad observations, bounded precision falls to 0.35 (21 false per world), still far above pairwise (0.05).
3. **When little is reachable, bounded proposes little.** In `sparse`, `incompatible` and `no_valid` it stays silent rather than filling its budget; `no_valid` gives zero useful for every generator. In `incompatible` the co-occurrence rule finds slightly more true claims (2.15 vs 1.65, CI includes 0) because some true effects lie outside the templates, at the cost of 19 false ones.
4. **The confidence values are not calibrated.** Bounded's Brier score (0.24–0.31) is no better than always answering 0.5. Its ranking helps order work, but the numbers should not be read as probabilities.
5. Fixture caveat: the templates encode the same causal semantics the world was generated with, and one author wrote the world, the generators and the judge. This shows that the candidate contract, filters and controls work. It does not show that template recombination finds real hypotheses.

## Next

- Calibrate confidence on a held-out set of worlds (or drop it in favour of a rank).
- A world whose hidden structure is not generated by the same rules (an independent fixture author, or a public causal benchmark), plus mediator and confounder cases where the chain template is wrong.
- Feed verified outcomes into the shared selection state (P1 contract) so that templates and sources that keep producing false claims lose priority.
