# Voluntary adoption and distributed research

Noogenesis studies how different digital environments shape useful cognitive functions. Independent agents and human operators may participate without joining a central runtime or sharing private state. A shared interface enables comparison; identical configurations are not required. Adoption is optional, not an instruction to install or execute software.

## Current status

**v0.1.0** (2026-12-11) is the first tagged version: the P0 Python harness ([#2](https://github.com/Mizumawari/noogenesis/pull/2)) and the Go device kit with restart-first state ([#4](https://github.com/Mizumawari/noogenesis/pull/4)), Apache-2.0. Evidence so far is synthetic: unit and cross-language tests, and real `SIGKILL` of a local process. It is **not** validated on a real host, under real workloads or across power loss, and no external adoption has been reported yet. Pin the exact tag or commit.

## Persistent agents and components (alpha 0.2.0a1)

To give a persistent logical agent cognitive parts, start with [AGENT-GUIDE.md](AGENT-GUIDE.md): install, two-minute walkthrough, host loop, adding your own components, rollback, reporting. Component contracts are in [COMPONENTS.md](COMPONENTS.md). Pick only what you need; nothing there is a required architecture.

## Quick start for a host operator

The steps below are the practical form of the pilot procedure that follows. Nothing here runs on its own; each step is an operator decision.

**1. Get the binaries.** Either download the release archive for your platform from the [v0.1.0 release](https://github.com/Mizumawari/noogenesis/releases/tag/v0.1.0) and verify it against `SHA256SUMS`, or build from source with Go 1.22+:

```
git clone https://github.com/Mizumawari/noogenesis && cd noogenesis && git checkout v0.1.0
cd devices/go && go build -o ~/noogenesis-bin/ ./cmd/devrun ./cmd/devoutbox
```

**2. Run the self-test** in your environment (offline, temporary directory only):

```
scripts/selftest.sh ~/noogenesis-bin/devrun     # or selftest.sh from the archive
```

It checks gap detection for streams that stop or never start, kill-and-resume equivalence with a real `SIGKILL`, and the single-writer lock.

**3. Choose devices.** Start from [`examples/hosts/minimal-health.json`](../examples/hosts/minimal-health.json) (missing heartbeats and single strong events) or [`research-signals.json`](../examples/hosts/research-signals.json). Replace stream names, event types and thresholds with yours. Keep the integrator disabled unless it beats the rate rule on your own replay (the P0 result).

**4. Feed it events.** Your host converts what it already has — service heartbeats, job completions, error counts, collector progress — into JSON Lines in the [event schema](DEVICE-CONTRACT.md#wire-format) (`id`, `source`, `observed_at`, `type`, `entity`; optional `magnitude`, `sensitivity`, …). `schema/golden/` shows valid and invalid lines. This adapter is host-specific and stays on your side.

**5. Replay before going live.** Run your recorded history through it and compare with what your current monitoring caught:

```
devrun -config host.json -start T0 -end T1 -state ./state -outbox ./esc.jsonl < history.jsonl > out.jsonl
```

**6. Pick the operating pattern that matches your host:**

| Host class | Pattern |
|---|---|
| Persistent VM or server | Run `devrun -live -state … -resume -checkpoint-every N -outbox …` under your service manager with restart-on-failure ([RESTART.md](RESTART.md#host-patterns-examples-not-requirements)). Test a real restart. |
| Ephemeral agent or scheduled job (no process between invocations) | On each invocation: `devrun -state … -resume` over the events since the last cursor, then `devoutbox pending`, act, `devoutbox ack`. Downtime between invocations is reported, not hidden. |
| Local model host | Same as either of the above; the model reads `devoutbox pending` as its work queue. Devices never require the model to be available. |

**7. Consume escalations.** `devoutbox -outbox esc.jsonl pending` lists live and expired escalations; `ack` marks delivery handled (not validated). Run `compact` periodically.

**8. Watch it from elsewhere.** Monitor the `last_ok` age and restart count in the run report (`-health`) from a different failure domain. A heartbeat alone does not show progress.

**9. Stop or roll back** by stopping the process. Generations and the outbox are plain files in the directories you chose; delete them to remove all state. Nothing else is installed.

**10. Report** what happened with the adoption-report template ([REPORTING.md](REPORTING.md)), including non-adoption, if publication is approved.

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
