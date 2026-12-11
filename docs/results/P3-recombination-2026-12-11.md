# P3: offline recombination into new candidate hypotheses, v2 (2026-12-11)

Follows the post-merge review on PR #11. Code: `noogenesis/hypotheses.py`.
Reproduce: `python -m noogenesis.experiments p3 --seeds 20 --json docs/results/p3-recombination-results.json` (seeds 3000–3019, about 16 s).

## What changed after review

- **Claim semantics.** A signed path product is a hypothesis about a total effect, not an identified effect. Each candidate states its estimand (`do(a)` on `c` in a context), evidence type (observational relations), assumptions (causal and correctly oriented links, no unobserved common cause, no cancelling path), a competing explanation with its own prediction, an interventional test (randomise the cause), and feasibility. The mediator-fixing test was removed. `rescue` claims an effect in another context, not "only there". New and true is reported as `new_true`, not as a verified result.
- **Memory semantics.** A raw contradiction is an observation; a moderation hypothesis is new unless it has itself been tested, so the moderation template is now reachable. A null result blocks both signs of an effect in its context. Candidates with the same claim from different templates are merged and keep all supporting paths.
- **rank_score** replaces "confidence": it orders candidates and is evaluated by AUC over the new claims each method proposes, not as a probability.
- **Fixtures** (fixed before the first run on seeds 3000–3019): the earlier five conditions plus `confounded` (hidden common causes create noncausal observed links), `opposing` (direct edges cancel two-hop paths), `correlated_sources` (one source contributes 40% of observations, half of them wrong) and `reversed` (30% of associations observed in the wrong direction). Null results now include some with an effect in another context, so that rescue can occur. Same author as the generators.
- **Baselines and ablations** at equal budget (k=2 candidates and 20 examined applications/pairs per tick, 20 ticks): retrieval, raw pairwise, pairwise with the same dedup and same-context filter (`pairwise_filtered`), an indexed directed two-hop rule (`two_hop`, the chain template alone), `rescue_only`, `moderation_only`, and `bounded` (all three).
- **Opportunity sets** are reported separately: new true claims reachable by the templates, and the union of new true claims found by any method.
- **Engineering.** Generators walk lazy iterators; examined items, index build, filtering, pool handling and ranking count as work. `MemorySnapshot` (generator-visible, hashed) is separate from `Truth` (evaluator only). The ledger is versioned, validated, bound to snapshot hash, generator, version, budget and agent, single-writer, with directory fsync. A run reloaded from the ledger equals the uninterrupted run (serialization equivalence). There is no candidate outbox or verified feedback yet.

## Results (20 worlds per condition; new true / new false per world)

| condition | reachable / union | pairwise | pairwise_filtered | two_hop | rescue_only | moderation_only | bounded |
|---|---|---|---|---|---|---|---|
| base | 28.1 / 28.4 | 2.6 / 26.5 | 2.4 / 14.75 | 20.35 / 5.5 | 0.25 / 0.3 | 7.15 / 2.75 | 20.35 / 5.5 |
| sparse | 6.0 / 6.7 | 1.85 / 19.65 | 1.05 / 9.4 | 3.1 / 0.7 | 0.35 / 0.0 | 2.9 / 0.85 | 5.15 / 1.1 |
| distractors | 14.2 / 14.6 | 2.15 / 29.65 | 1.15 / 15.7 | 9.65 / 19.65 | 0.05 / 0.1 | 3.25 / 9.55 | 9.65 / 19.65 |
| incompatible | 2.5 / 4.2 | 3.1 / 21.0 | 1.75 / 12.7 | 2.45 / 0.85 | 0.1 / 0.1 | 0.0 / 0.0 | 2.45 / 0.85 |
| no_valid | 0.0 / 0.0 | 0.0 / 2.85 | 0.0 / 1.05 | 0.0 / 0.2 | 0.0 / 0.0 | 0.0 / 1.1 | 0.0 / 1.3 |
| confounded | 23.8 / 23.8 | 2.55 / 28.15 | 1.8 / 15.1 | 16.1 / 10.55 | 0.15 / 0.05 | 6.55 / 2.5 | 16.1 / 10.55 |
| opposing | 16.8 / 17.1 | 2.2 / 28.3 | 1.5 / 17.55 | 10.35 / 12.1 | 0.3 / 0.15 | 5.35 / 2.45 | 10.35 / 12.1 |
| correlated_sources | 16.4 / 17.9 | 2.5 / 25.7 | 1.4 / 14.9 | 12.25 / 9.35 | 0.1 / 0.1 | 4.15 / 7.1 | 12.25 / 9.35 |
| reversed | 12.6 / 15.3 | 3.45 / 24.35 | 3.1 / 13.6 | 9.1 / 20.0 | 0.3 / 0.05 | 3.25 / 1.3 | 9.25 / 19.95 |

Retrieval proposes 40 claims that are never new. `none` proposes nothing.

| condition | bounded − two_hop (new true) | bounded − pairwise_filtered (new true) | bounded − pairwise_filtered (new false) | bounded rank AUC | bounded precision |
|---|---|---|---|---|---|
| base | +0.0 [+0.0, +0.0] | +17.95 [+15.2, +20.65] | -9.25 [-11.1, -7.55] | 0.443 | 0.786 |
| sparse | +2.05 [+1.1, +3.1] | +4.1 [+2.85, +5.5] | -8.3 [-10.2, -6.35] | 0.344 | 0.762 |
| distractors | +0.0 [+0.0, +0.0] | +8.5 [+6.9, +10.25] | +3.95 [+0.6, +6.9] | 0.512 | 0.325 |
| incompatible | +0.0 [+0.0, +0.0] | +0.7 [+0.3, +1.15] | -11.85 [-14.3, -9.55] | 0.395 | 0.575 |
| no_valid | +0.0 [+0.0, +0.0] | +0.0 [+0.0, +0.0] | +0.25 [-0.4, +1.0] | None | 0.0 |
| confounded | +0.0 [+0.0, +0.0] | +14.3 [+12.15, +16.45] | -4.55 [-6.8, -2.15] | 0.499 | 0.598 |
| opposing | +0.0 [+0.0, +0.0] | +8.85 [+6.75, +10.8] | -5.45 [-8.05, -2.9] | 0.552 | 0.447 |
| correlated_sources | +0.0 [+0.0, +0.0] | +10.85 [+8.75, +12.95] | -5.55 [-7.5, -3.6] | 0.459 | 0.569 |
| reversed | +0.15 [+0.0, +0.4] | +6.15 [+3.85, +8.65] | +6.35 [+3.05, +9.5] | 0.542 | 0.319 |

## Reading

1. **Almost all of bounded's gain comes from the chain template.** Bounded and the plain indexed two-hop rule make identical proposals in six of nine conditions. Only where chains do not fill the budget (`sparse`) does moderation add something (+2.05 new true). Moderation candidates are valid and fairly precise on their own (`moderation_only`, e.g. 7.15 true / 2.75 false in base), but when chains fill the budget, bounded's ranking does not reach them. Rescue rarely fires. A simple rule is enough here.
2. **Template recombination beats co-occurrence even with the same dedup and context filter** (base +17.95 new true, −9.25 new false). The exceptions are `distractors` and `reversed`, where it also proposes more false claims than the filtered pairwise rule (+3.95 and +6.35).
3. **The fixtures aimed at causal mistakes cost precision.** Precision falls from 0.79 (base) to 0.60 (confounded), 0.45 (opposing), 0.57 (correlated sources) and 0.32 (reversed). The templates have no defence against these structures; only the interventional test would expose them.
4. **rank_score is uninformative:** its AUC is between 0.34 and 0.55, so it does not separate true from false claims. Ordering by link strength and source independence does not help.
5. With nothing to find (`no_valid`), every method finds zero true claims. Bounded still makes 1.3 false proposals per world, so it is not fully silent.
6. Caveat: one author wrote the worlds, templates and judge. The new conditions test mechanisms the templates do not model, but they are not independent fixtures.

## Next

Per the review, the next step is a small offline closed loop (P1/P2/P3 together): typed evidence, bounded selection and recombination, inspectable candidate, mock authorised evaluator, verified outcome, then changed template/source priority and open questions, and the next candidate. It will be compared against a fixed baseline, no feedback, reset, persistent feedback and state swap at matched cost, with delayed or noisy feedback, frozen history, no-opportunity and abstention cases.
