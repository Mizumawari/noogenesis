# Does a local ranking signal improve P1 selection?

Offline experiment for [issue #5](https://github.com/Mizumawari/noogenesis/issues/5), based on
`c3c9c7a6632074b6f5ab7140f35616a18a517039`. The candidate improved recall over P1 when
the local score was predictive. It lost to P1 when the score was misleading. Keep the
candidate experimental. No component defaults changed.

```sh
python -m unittest tests.test_selector_replay
python -m noogenesis.selector_replay
```

## Protocol

- The selector in `examples/compositions/research-p3-p1.json` ranks by remembered topic
  interest, breaking ties by ID. The candidate adds a local score to the same interest
  capped at 1, so memory alone cannot exceed the range of local scores. Reject general
  adoption if it loses to the current selector or a simpler priority queue in any world.
- Seeds 5100–5119, 100 ticks each, six unique offers per tick, two one-unit reviews,
  no backlog. All six policies get identical offers, labels and delivery schedules
  for each seed and world. Labels and delivery flags stay with the evaluator.
  The 480 policy runs took about three CPU seconds in Python 3.12. Review budgets match.
  CPU time can vary by policy. No model calls. No tuning on these seeds.
- Each offer draws a topic uniformly from 12 and a score uniformly from [0,1).
  The probability of a positive is
  `0.02 + 0.4 * active + 0.4 * signal**3`, with active equal to 0 or 1. Three topics are active. The signal equals the score
  in the stable and drift worlds. Drift redraws active topics every 20 ticks.
  Two stress tests keep topics stable and replace the signal by 0.5 or 1 minus the score.
  Positive counts vary across worlds. Compare methods within each world.
- A selected item's result arrives before the next choice, with 10% missing and 10%
  delivered twice, including a final review step. Missing reviews teach nothing.
  P1 deduplicates by proposal ID. The discounted UCB control takes one update per
  reviewed ID. The harness directly exercises selector methods, including duplicate
  inputs that normal runtime delivery would already filter.
- Fixed takes the first scores ≥0.75 then fills in arrival order. Priority queues by
  score. Reset recreates P1 every tick. P1 uses the registered `p1-interest@1.0.0`
  defaults. Blend uses the capped bonus above. Discounted UCB adds the existing
  `feedback._DUCB` bonus to the score.

## Positive selections out of 4,000 reviews per cell

Each column covers 12,000 offers. Divide by the positive count for recall or by
4,000 for precision. The JSON also reports missed positives, missing and repeated
reviews, confirmed hits and paired differences.

| Policy | Stable (2,681 positives) | Drift (2,643) | Uninformative (2,097) | Inverted (2,709) |
| --- | ---: | ---: | ---: | ---: |
| Fixed | 1,239 | 1,207 | 691 | 688 |
| Priority | 1,332 | 1,309 | 700 | 542 |
| Reset | 884 | 874 | 697 | 903 |
| P1 | 1,330 | 1,075 | 1,126 | 1,427 |
| Blend | 1,548 | 1,269 | 1,128 | 1,202 |
| Discounted UCB | 1,553 | 1,321 | 1,122 | 1,129 |

For stable topics, blend's mean gain over P1 was 10.90 hits per seed (paired 95%
bootstrap interval 7.00 to 14.65), versus −0.25 (−2.70 to 2.15) relative to UCB.
With drift, blend trailed priority by 2.00 (−4.90 to 0.85) and UCB by 2.60
(−4.50 to −0.80). With inverted scores it lost 11.25 (−14.70 to −7.95) to P1.
These intervals are descriptive, with 2,000 bootstrap samples and no multiplicity adjustment.

The evaluator can see outcomes the selector never received. For example, of blend's
1,548 stable hits, 1,374 were confirmed. Of all 4,000 selections, 416 lacked feedback
and 428 received a second copy. Tests check that duplicate feedback and JSON
save/reload leave choices unchanged on a separate fixture.

This synthetic score is a controlled input. [P3](P3-recombination-2026-12-11.md)
found weak discrimination in actual generated rankings. Test on independently
labeled proposals before changing selection. This experiment measures neither
novel hypothesis generation nor host restarts or downstream decision benefit.
