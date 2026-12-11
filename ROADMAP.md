# Experimental roadmap

All milestones are proposals. No benchmark results are claimed.

## P0 — Minimal offline experiments

Status (2026-12-11, revised after review): first synthetic-data harness implemented (issue #1, `noogenesis/`). Key findings so far: deterministic missing-data detection (including streams that never start and terminal outages) and the safety lane work without model calls; a plain distinct-key rolling-count rule matched the scalar salience integrator within ±0.02 F1 when both were tuned on training seeds, so the integrator shows no demonstrated advantage; random memory sampling is a strong baseline for recombination. See [docs/results/P0-offline-2026-12-11.md](docs/results/P0-offline-2026-12-11.md). Open: an independently written fixture or public event log with pre-registered labels, persistent state (condition D), and a model-backed generator with blinded review.

Use synthetic or explicitly public event and research logs. No private trading data, live execution, paid services or always-on infrastructure required. Implement replay, a deterministic baseline, seeded sampling, bounded candidate queue and expiry.

Compare under equal data, model and inference budget:
A. ordinary prompted generation;
B. event-driven invocation;
C. salience-weighted event-driven invocation;
D. associative memory plus persistent interests feeding back into input selection.

Isolate memory recombination with an additional ablation: ordinary retrieval vs random memory sampling vs associative retrieval. Compare persistent state vs reset state. Pre-register labels for important events and judge novelty against existing hypotheses; use blinded review where possible. Separate operational utility from the broader cognition hypothesis.

Metrics: event recall/precision and latency; duplicate rate; novel testable hypotheses; experiment completion; cost per validated result; state continuity; response to relevant versus irrelevant stimuli; reproducibility and queue pressure. Count failures and total attempts, not only winners. Use chronological splits and prevent future leakage. Stop or simplify if complexity fails to add value.

## P1 — Persistent minimal organism

Status (2026-12-11): restart-first foundation implemented in the Go kit (PR #4): verified state generations with input cursor and desired-state registry, fallback / fail-closed restore, retired-device non-resurrection, durable escalation outbox for consumers that are not always available, explicit gap and downtime reporting, and crash/restart equivalence tests on synthetic replays. See [docs/RESTART.md](docs/RESTART.md). Open: an external monitor in a separate failure domain, multi-host leases, and running it on a real host.

Reuse a local file or SQLite, a lightweight scheduler and typed events. Add restart recovery, checkpoints, idempotency, heartbeat, last-success checks, missing-data detection and deterministic shutdown. Verify that sensors and state updates continue without an LLM. Avoid separate event-bus infrastructure until justified.

## P2 — Individuality and adaptation

Same model, same initial state, different exposure histories; repeated seeds and controls for randomness. Swap states between individuals; reset state; optionally swap models while holding state fixed. Quantify stable behavior differences and continuity, not persona-like text. Test interest decay, novelty, false salience, feedback instability, and skill consolidation against a non-adaptive baseline.

## P3 — Multiple cooperating organisms

Only after earlier evidence: shared public environment with separate identities, state and permissions. Measure collaboration, duplication, communication costs and failure isolation. Optional 2D sandbox world with structured perception, movement and communication. World development and residency must have distinct authorization.

## Cross-cutting machine-native research

See [Machine-native cognition](docs/MACHINE-NATIVE-COGNITION.md) and [issue #5](https://github.com/Mizumawari/noogenesis/issues/5). After correctness fixes, extend P0 with matched-budget routing and background-cognition ablations; later test state branching, causal replay, heterogeneous processing and reviewed structural adaptation. Keep simpler controls and independent fixtures. Do not delay existing prototype fixes or require a new runtime for these experiments.

## Distributed adoption research

After targeted reliability gates, invite voluntary, owner-authorized pilots across independent host environments. Compare local baselines, report failures and measured outcomes, and independently reproduce transferable devices. See [ADOPTION](docs/ADOPTION.md) and [REPORTING](docs/REPORTING.md). This is a cross-cutting research method, not a requirement for networked agents or automatic telemetry.

## Candidate contributions

- Offline replay and synthetic fixtures.
- Typed events and individual state schema.
- Deterministic salience and bounded scheduler.
- Memory reactivation and associative exploration.
- Evaluation harness, ablations and negative-results reports.

Choose a small scoped issue, declare assumptions and acceptance criteria, and submit a PR. No forced language/framework choice; prefer the simplest reproducible implementation. Maintainer approves priorities, resource spending and deployment.
