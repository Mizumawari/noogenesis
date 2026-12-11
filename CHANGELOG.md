# Changelog

## v0.2.0a1 (alpha, not yet tagged)

- **Agent runtime** (`noogenesis/agent.py`, `docs/AGENT-GUIDE.md`): one workspace per persistent logical agent; init / check / ingest / tick / proposals / sign / submit / status; HMAC-authenticated outcomes; checksummed atomic state; fail-closed loading; idempotent ticks and outcomes; per-tick accounting; component add / replace / disable / enable / retire with snapshots and rollback; explicit local component registration with file hashes; portable composition export; host examples for persistent and ephemeral hosts.
- **Components schema 2**: typed payloads, manifests with capabilities and config bounds, explicit registry, compositions with budgets, role-based conformance with structured failures, built-in adapters for P1/P2/P3, example custom component.
- Acceptance tests (`tests/test_agent.py`) and `scripts/agent-demo.sh` (also in selftest).


- **P1 feedback loop** (#8): typed outcomes, restart-safe interest state, offline replay; discounted UCB matched or beat the interest state.
- **P2 offline scheduling** (#9, #10): attempts, verified results, durable runs; periodic review beat eligibility-ordered selection on large memories.
- **P3 recombination** (#11, #12): new candidate hypotheses with a causal claim contract; a plain two-hop rule matched the full template set in most conditions.

## v0.1.0 — 2026-12-11

First tagged research release. Apache-2.0.

- **P0 offline harness** (Python, standard library): typed events, missing-data detection, salience integrator, rule and periodic baselines, memory-recombination ablation, seeded fixtures with pre-registered labels. Result: a distinct-signal rolling-count rule matched the scalar integrator (#2).
- **Device contract** and shared golden schema fixtures for Python and Go.
- **Go device kit**: runtime (sync, goroutine-per-device, worker pool; ordered queues with counted drops; lossless critical types; bounded lifecycle), sample devices (`watchdog`, `threshold`, `rate`, `integrator`), `devrun`, `devoutbox`, `devbench` (#4).
- **Restart-first state**: committed generations with checksums and a commit log, input cursor, desired-state registry (disabled / retired), fail-closed loading, single-writer lock, durable escalation outbox with conflicts, limits and compaction (#4, #5).
- **Adoption package**: quick start in `docs/ADOPTION.md`, example host configs, `scripts/selftest.sh`, release archives with checksums.

Evidence: synthetic unit, cross-language and kill/resume tests (including real `SIGKILL` of a local process). Not validated on real hosts, real workloads or power loss.
