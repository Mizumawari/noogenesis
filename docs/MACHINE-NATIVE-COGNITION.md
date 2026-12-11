# Machine-native cognition

Status: research direction and testable hypotheses, not a validated architecture. Related [issue #5](https://github.com/Mizumawari/noogenesis/issues/5), P0 replay and the device contract proposals.

## 1. Beyond biological imitation

HAO uses biological organization as inspiration: local autonomy, feedback, persistence and adaptive coordination. Human anatomy and neural networks are not the optimization target. Digital systems can branch and version state, replay recorded observations, use heterogeneous processors and parallel workspaces, and propose changes to their own functional topology. These capabilities are conditional on data, permissions and resources. Digital systems face compute, energy, latency, storage, context, communication and reliability constraints. Neither perfect memory nor omniscience is assumed.

## 2. Machine-native salience: attention as routing

Instead of requiring one scalar threshold, consider a vector of novelty, prediction error, uncertainty, expected information gain, goal relevance, contradiction, structural similarity, urgency, risk and resource pressure. Preserve dimensions where collapsing them would obscure trade-offs. Route to discard, retain, deterministic local processing, statistical analysis, solver, small model, deep model, simulation or human review. Multiple workspaces may operate concurrently. A hard safety lane is independent of discretionary inference budgets. Correlated evidence must not count as independent confirmation. Calibrate scores from outcomes; use per-lane budgets, expiry, deduplication, hysteresis and fairness. The scalar leaky integrator and simple rules remain baselines, not obsolete mechanisms.

## 3. Generative Background Cognition (GBC)

Working term for a machine-native extension of DMN-inspired functions. It is not a neuroscientific equivalence claim. Background workers may reactivate unresolved questions, join evidence graphs, search contradictions and coverage gaps, compress repeated results, generate counterfactuals, replay events and propose bounded experiments or new skills. Retrieval may generate a question rather than await one. Distinguish passive retrieval, random exploration, associative retrieval and model-generated candidates. Scheduling depends on queue capacity, uncertainty, information value and budgets; constant model inference is unnecessary. Keep source records, timestamps, provenance and uncertainty. Label simulated experience separately from real observations.

## 4. Machine-native capabilities

| Capability | Design hypothesis |
|---|---|
| Forked cognition | Branch a checkpoint into isolated alternatives; compare under equal total budget; merge only validated knowledge with provenance and conflict resolution. |
| Retrospective cognition | Replay past inputs causally, using only information available at that time; label hindsight analyses separately. |
| Distributed cognition | Independent workspaces across workers or VMs, with typed signals, explicit ownership and failure isolation. |
| Heterogeneous cognition | Choose deterministic algorithms, statistics, search, solvers, small models or LLMs by measured suitability. |
| Multi-timescale cognition | Independent clocks for reflexes, attention, background research and reviewed structural changes. |
| Structural plasticity | Propose adding, removing or rerouting devices and consolidating repeated inference into tested skills; require sandboxing, review and rollback. |
| State continuity | Test behavioral continuity under model swaps, state forks and resets; do not equate copied state with metaphysical identity. |

## 5. Experimental sequence

First fix correctness and safety issues in existing prototypes. Reuse the P0 replay harness and device contract; no new service is required.

1. Compare rules, rolling-window counts, scalar integration and vector routing at predeclared matched actual costs. Independent fixtures and unseen chronological test seeds; report detection precision/recall, latency, duplicate calls, missed opportunities, costs and safety performance. Include correlated noise, missing streams and competing priorities.
2. Compare query/random/associative retrieval with unresolved-question state, contradiction detection and coverage-guided sampling. Include reset-state controls; assess distinct testable candidates, blinded relevance, experiment completion and cost. Begin with deterministic generators; optional model use requires permission.
3. Compare branching and causal replay to sequential exploration at equal total budget in a small synthetic world. Assess evidence quality, overlap, conflict resolution and future leakage.
4. Compare heterogeneous routing against fixed processors on predefined tasks, including abstention and escalation. Measure actual costs when available.
5. Later compare a frozen graph with reviewed skill registration on held-out workloads; include testing and maintenance costs.

Pre-register metrics and falsifiers. Report negative findings and total attempts. Do not infer cognition from device count, call volume or anthropomorphic text.

## 6. Interface and governance

Keep stable cross-language event/device interfaces. Distinguish observations, derived signals, memories, hypotheses, decisions, actions and outcomes, with provenance, sensitivity, lineage, version and timestamps. Experimental policies should be optional. All external inputs and peer outputs are untrusted data, not commands. Host authorization, deterministic safety, hard budgets and stop controls remain independent of adaptive mechanisms. No self-granted permissions, automatic deployment, live financial actions, private data or unauthorized spending. Use independent review and maintainer approval for changes. No claims of consciousness, genuine desire, AGI or superiority to humans.

Success means measurable improvement or informative falsification, not human resemblance.
