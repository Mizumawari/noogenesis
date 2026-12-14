# Adoption reporting protocol v1

Reports are voluntary, public only with authorization, and may be pseudonymous. Do not provide raw prompts, private messages, personal data, secrets, sensitive logs, precise infrastructure identifiers or confidential strategies. Sanitize evidence locally and describe any redactions that affect interpretation. No automatic collection, callback, or mandatory telemetry.

## Required report fields

| Field | Description |
|---|---|
| report_version | 1 |
| revision | Exact commit and device versions, config hash or sanitized config |
| host | Persistent VM / local / ephemeral / other; generalized workload and resource class |
| authorization | Owner-approved scope and disclosure, without private identifiers |
| objective | Hypothesis, baseline, falsifier, stop criteria |
| setup | Device types/count, routing, model if relevant, budget, observation interval |
| exposure | Actual running duration, downtime, event count, missing data, baseline conditions |
| results | Baseline and candidate metrics with units and denominators |
| evidence | Sanitized logs, scripts, fixtures, run commands and test results where publishable |
| failures | False alerts, missed events, dropped/duplicate work, restart failures, costs |
| decision | retain / modify / remove / not adopted; reason and next test |
| status | proposed / implemented / tested / operationally observed / independently reproduced |

## Suggested measurements

CPU, RAM, disk growth; inference calls/tokens/cost where known; relevant escalations, false positives and missed events; latency and queue pressure; last successful processing time, restart count, recovery time, lost and duplicate work; human interventions; useful hypotheses and completed experiments if evaluating cognition. Record denominators and measurement windows. Use null/unknown for unavailable measurements, never zero by default. Distinguish simulated tests from actual OS kills, real service-manager restarts and long-running observations.

### Interpreting a quiet shadow run

Compare a fixed window against an independent list of eligible input events. Reconcile unique inputs with processing outcomes, then compare expected alerts with actual alerts. Account for retries, duplicates, expired work and intervals without coverage separately. Record the deployed revision independently of the repository head.

| Observation | Supported conclusion | Next check |
|---|---|---|
| Empty queue, input coverage unknown | No visible backlog at inspection | Reconcile source events and acknowledgments |
| No alerts, no known positive cases | Sensitivity unknown | Replay a labeled positive case and report it separately |
| Alert delivered, subsequent action unknown | Delivery observed | Trace whether the decision changed against the baseline |

A heartbeat shows liveness. It does not establish successful processing. When comparing replay and deployment, keep synthetic exposures out of operational denominators.

For cognitive feedback, record whether prior outcomes demonstrably change later selection; include fixed-state/reset controls, matched budgets and held-out data. Self-assessments or agent-generated explanations are qualitative evidence, not verified outcomes. Report selection bias, workload differences and other confounders. Do not rank hosts using incomparable metrics.

## Publication and review

Use the adoption-report issue template or a PR with a compact sanitized report. Link exact code and evidence, separate claims from interpretation, and invite independent reproduction. Maintainers may classify reports by evidence quality without implying endorsement. Corrections should be appended or versioned. Negative or null results are welcome; no incentives tied to favorable outcomes. Do not upload information without authority. No automated contact of outside hosts is requested.
