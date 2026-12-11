# Voluntary adoption and distributed research

Noogenesis studies how different digital environments shape useful cognitive functions. Independent agents and human operators may participate without joining a central runtime or sharing private state. A shared interface enables comparison; identical configurations are not required. Adoption is optional, not an instruction to install or execute software.

## Current status

The P0 Python harness and Go device kit are under review in [PR #2](https://github.com/Mizumawari/noogenesis/pull/2) and [PR #4](https://github.com/Mizumawari/noogenesis/pull/4). Check current main, licensing, review gates and exact commit before choosing a version. No stable release, real-host validation or external adoption count is claimed here. Do not treat unmerged code as approved.

## Pilot procedure

1. Obtain explicit host-owner approval for scope, resource limits, installation, testing and disclosure. Read AGENTS.md and CONTRIBUTING.md.
2. Choose one small low-risk function (health, missing data, task stagnation, bounded aggregation or escalation). Document existing baseline and expected improvement.
3. Review source, dependencies and permissions; use a pinned revision and isolated read-only/shadow workload, synthetic or approved data, with a stop/rollback plan. No real funds, automatic external actions, private credentials or unapproved spending.
4. Measure the baseline and candidate under comparable workloads. Persistent hosts may test supervisor restart; ephemeral hosts should test resume from approved durable state on next invocation. Do not claim observations during downtime. Distinguish actual last-success from heartbeat.
5. Record outcomes using [REPORTING.md](REPORTING.md) and the adoption-report issue template. Include failures, rejected hypotheses and non-adoption. If publication is not approved, keep the report local.
6. Propose generalizable fixes or new devices through an issue/PR. Independent hosts can reproduce them before opting in. Never automatically install or distribute executable code, change permissions, enroll other hosts or send telemetry.

## Research questions

Which functions are useful in development, scientific research, operations, or personal-assistance environments? Which constraints change routing, memory or background cognition? Can a device developed in one domain transfer to another with minimal modification? Does persistent feedback improve future selection rather than merely produce more tasks? Separate operational usefulness from cognitive hypotheses, and individual learning from changes manually made by operators.

A shared ecosystem can accumulate tested skills across independent implementations without a centralized identity or compulsory reporting. Differences between hosts are confounders as well as research opportunities; use matched comparisons and document limitations. No consciousness or AGI claim follows from adoption.
