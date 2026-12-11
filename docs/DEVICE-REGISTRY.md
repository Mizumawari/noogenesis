# Device registry (initial research index)

This is a manually reviewed index, not an installer, marketplace or trust authority. No automatic discovery, code execution or registration is enabled. Hosts select devices independently after reviewing source and obtaining permission.

| Device | Version | Purpose | Current evidence/status |
|---|---|---|---|
| watchdog | 1.1.0 | Missing heartbeat (per source and entity, including streams that never start) and recovery | v0.1.0. Synthetic unit tests; output identical to the Python detector on 20 fixtures; kill/resume tests |
| threshold | 1.1.0 | Single-event magnitude rule; the baseline for smarter devices | v0.1.0. Synthetic unit tests |
| rate | 1.1.0 | Rolling count of distinct signals per entity | v0.1.0. Matched the integrator in the P0 offline comparison (#2) |
| integrator | 1.1.0 | Decaying activation with hysteresis | v0.1.0. No advantage over `rate` in P0; ship disabled unless your replay shows otherwise |

All four are `observe` or `advise`; none acts on anything. Evidence is author-run synthetic testing, not independent reproduction or real-host operation. Do not adopt a component merely because it is listed.

## Proposed contribution fields

Name, immutable source revision, version, purpose, input/output schemas, dependencies, required capabilities, sensitivity handling, resource limits, state version and restart behavior, baseline, tests, adoption evidence, failure modes, applicable environments and license. Include rollback/removal steps and compatibility. Report independent reproductions and negative results separately. A new device is a hypothesis until tested; a manifest does not confer permissions.

Candidate categories: sensory, signal routing, memory, background cognition, prediction, health/resource regulation, recovery and evaluation. These are descriptive rather than a required biological taxonomy. Keep reusable devices separate from private data, models, goals or state. License compatibility and maintainer review are required before inclusion.
