# Changelog

## v0.1.0 — 2026-12-11

First tagged research release. Apache-2.0.

- **P0 offline harness** (Python, standard library): typed events, missing-data detection, salience integrator, rule and periodic baselines, memory-recombination ablation, seeded fixtures with pre-registered labels. Result: a distinct-signal rolling-count rule matched the scalar integrator (#2).
- **Device contract** and shared golden schema fixtures for Python and Go.
- **Go device kit**: runtime (sync, goroutine-per-device, worker pool; ordered queues with counted drops; lossless critical types; bounded lifecycle), sample devices (`watchdog`, `threshold`, `rate`, `integrator`), `devrun`, `devoutbox`, `devbench` (#4).
- **Restart-first state**: committed generations with checksums and a commit log, input cursor, desired-state registry (disabled / retired), fail-closed loading, single-writer lock, durable escalation outbox with conflicts, limits and compaction (#4, #5).
- **Adoption package**: quick start in `docs/ADOPTION.md`, example host configs, `scripts/selftest.sh`, release archives with checksums.

Evidence: synthetic unit, cross-language and kill/resume tests (including real `SIGKILL` of a local process). Not validated on real hosts, real workloads or power loss.
