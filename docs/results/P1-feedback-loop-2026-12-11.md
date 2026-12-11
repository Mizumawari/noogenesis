# P1: minimal persistent feedback loop (2026-12-11)

Follows issue #5. Code: `noogenesis/interest.py`, `noogenesis/feedback.py`.
Reproduce: `python -m noogenesis.experiments feedback --seeds 20 --json docs/results/p1-feedback-results.json`.

## Setup (pre-declared, unchanged after the first run)

30 topics; 10 sessions x 20 steps; 15 stimuli per step, budget 3 per step.
5 topics are fruitful (P(important) 0.35 vs 0.03). Stationary world: fruitful
set fixed. Shifting control: fruitful set redrawn every session. Mock
processor (no model). Policies see identical stimuli and budget:

- A rule: highest magnitude
- B rule + one random exploration slot (no memory)
- C B + persistent interest state (outcome-updated, half-life 40 steps), saved and reloaded at every session boundary
- D C with the state reset at every session boundary

## Results (20 seeds, mean ± sd)

| world | policy | recall | precision | recall, 2nd half | budget on stale topics |
|---|---|---|---|---|---|
| stationary | A | 0.424 ± 0.027 | 0.171 | 0.420 | – |
| stationary | B | 0.366 ± 0.031 | 0.147 | 0.365 | – |
| stationary | C | **0.485 ± 0.040** | 0.195 | **0.505** | – |
| stationary | D | 0.417 ± 0.037 | 0.168 | 0.418 | – |
| shifting | A | 0.431 ± 0.024 | 0.180 | 0.430 | 0.116 |
| shifting | B | 0.381 ± 0.027 | 0.159 | 0.384 | 0.117 |
| shifting | C | 0.397 ± 0.025 | 0.166 | 0.394 | **0.176** |
| shifting | D | 0.424 ± 0.032 | 0.177 | 0.431 | 0.104 |

Restart equivalence: C reloaded from disk 9 times gives exactly the same
selections as C kept in memory (test `test_restart_equivalence_of_persistent_state`).

## Reading

1. Persistence is what helps, not the interest mechanism alone: C beats D
   (reset) by about 0.07 recall in the stationary world, and D is no better
   than the plain rule A.
2. Exploration without memory costs recall (B < A in both worlds): the
   spent slot is mostly wasted when nothing learns from it.
3. Persistence has a cost when the world changes: in the shifting control C
   is worse than A and D, and spends about 18% of its budget on topics that
   were fruitful last session but no longer are (A 12%, D 10%).
4. Caveat: one author built the world and the policies, and the stationary
   world is built so that memory can help. The C-vs-A gain there is
   expected by construction. The informative findings are 1 and 3:
   memory must survive restarts to matter, and it needs a staleness check
   (decay tied to observed refutations, or a drift detector) before it is
   trusted in non-stationary settings.

## Next

- Add a drift guard (e.g. drop interest when recent outcomes on a topic
  turn to refuted) and re-run both worlds; success = keeps most of the
  stationary gain while removing the shifting-world penalty.
- Replace the synthetic world with a public dataset before any claim
  beyond this fixture.
