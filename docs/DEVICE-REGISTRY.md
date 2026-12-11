# Device registry (initial research index)

This is a manually reviewed index, not an installer, marketplace or trust authority. No automatic discovery, code execution or registration is enabled. Hosts select devices independently after reviewing source and obtaining permission.

| Device | Purpose | Current evidence/status |
|---|---|---|
| watchdog | Missing heartbeat and recovery | Proposed Go kit PR #4; author-reported synthetic tests |
| threshold | Simple magnitude rule | Proposed Go kit PR #4 |
| rate | Rolling distinct-signal count | Proposed Go kit PR #4; corresponding offline baseline in PR #2 |
| integrator | Decaying activation and hysteresis | Proposed Go kit PR #4; offline comparison in PR #2 |

These entries refer to open implementation PRs at publication, not released or independently validated devices. See [PR #2](https://github.com/Mizumawari/noogenesis/pull/2) and [PR #4](https://github.com/Mizumawari/noogenesis/pull/4) for current status. Do not adopt a component merely because it is listed.

## Proposed contribution fields

Name, immutable source revision, version, purpose, input/output schemas, dependencies, required capabilities, sensitivity handling, resource limits, state version and restart behavior, baseline, tests, adoption evidence, failure modes, applicable environments and license. Include rollback/removal steps and compatibility. Report independent reproductions and negative results separately. A new device is a hypothesis until tested; a manifest does not confer permissions.

Candidate categories: sensory, signal routing, memory, background cognition, prediction, health/resource regulation, recovery and evaluation. These are descriptive rather than a required biological taxonomy. Keep reusable devices separate from private data, models, goals or state. License compatibility and maintainer review are required before inclusion.
