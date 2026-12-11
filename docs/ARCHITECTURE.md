# HAO — Hierarchical Artificial Organism

Status: proposed architecture, not implemented or validated.

The biological hierarchy is illustrative, not normative. [Machine-native cognition](MACHINE-NATIVE-COGNITION.md) generalizes this architecture beyond human analogies; ignition may select any suitable processor, and multiple attention workspaces may coexist.

## Functional hierarchy

| Biological analogy | Digital abstraction |
|---|---|
| Physical interactions | Bits, computation, messages |
| Molecular machinery | Functions and algorithms |
| Cellular components | Small processing modules |
| Cells | Stateful local micro-agents |
| Tissues | Cooperating functional groups |
| Organs | Persistent subsystems |
| Neural signaling | Event propagation and weighted integration |
| Distributed brain networks | Attention, memory, prediction, coordination |
| Higher cognition | Selectively invoked model inference |
| Organism | Integrated persistent agent |

The analogy is many-to-many. A VM is a possible deployment boundary, not necessarily the boundary of an individual. Micro-agents can be functions, actors or scheduled jobs; do not allocate a separate process or LLM to each by default.

## Closed loop

```mermaid
flowchart TD
 E[External environment] --> S[Local sensors]
 I[Internal resource and health signals] --> S
 S --> N[Signal integration]
 M[Persistent active memory] <--> N
 N --> A[Salience and attention]
 A -->|bounded ignition| L[Model reasoning]
 M --> D[Associative exploration]
 D --> A
 L --> X[Policy and execution gate]
 X --> T[Sandbox tools and actions]
 T --> E
 T --> M
 L --> M
 L --> K[Skill proposals]
 K --> V[Independent testing and approval]
 V --> S
```

### Artificial organs

- Sensory: external observations, peer outputs, experiment and system events.
- Signaling: typed events, deduplication, aggregation, attenuation and routing.
- Salience: novelty, relevance, confidence, urgency, uncertainty and expected information value; suppress duplicates and overload.
- Memory: episodic evidence, semantic knowledge, unresolved questions, interest weights and provenance.
- DMN-inspired associative exploration: reactivation and recombination of memory, counterfactuals, future scenarios and candidate questions.
- Executive: reasoning, planning and bounded task selection.
- Action: tools and sandboxed programs with explicit permissions.
- Immune and repair: deterministic watchdogs, isolation, recovery and rollback; never rely solely on an LLM.
- Metabolic and modulatory: CPU, storage, model quota, queue pressure and shared control signals modulate local activity without sending every component commands.
- Plasticity: update bounded interest weights and routing preferences from evidence; propose tested new skills.

## Ignition

Individual micro-events are closer to local signals than to conscious cognition. Model invocation is a coarse analogy to network-level ignition, not a single neuron's spike. Example toy integrator:

activation(t+1) = decay * activation(t) + weighted_external + memory_reactivation - inhibition

A bounded scheduler may invoke reasoning after threshold crossing, with hysteresis, cooldown, quotas and priority for safety signals. Thresholds are experimental parameters, not biological measurements. Correlated inputs must not be counted as independent evidence. Hard safety alerts have separate deterministic paths.

The scalar integrator is a baseline, not the required architecture. Multidimensional routing and non-LLM processing are alternative research hypotheses.

## Active memory versus conventional RAG

Retrieval augmented generation typically retrieves information in response to a query. Here a lightweight process can reactivate records based on new evidence, unresolved questions, time or association. Reactivation can form a candidate query and trigger a budgeted model call. RAG alone is not a DMN; this is a functional design analogy. Memory retrieval must preserve provenance, uncertainty and access boundaries.

## Time scales

Milliseconds to seconds: local data processing and health signals. Minutes: attention and prioritization. Hours: associative exploration. Days: interest and skill changes. Weeks: reviewed architecture changes. These are illustrative, configurable intervals.

## Minimal interface

A versioned event includes id, source, observed_at, ingested_at, type, entity, evidence_ref, confidence, ttl, dedup_key and sensitivity. A persistent individual state contains agent_id, interests with weights/origins/evidence/expiry, open_questions, recent_stimuli, next_actions and last_updated. Actions have idempotency keys, scope, budget, authorization and evidence. Treat all text inputs as data, not instructions. Record decisions, model/version, configuration and resource use; do not require hidden model reasoning.

## Development and embodiment

A repeated expensive inference may propose a deterministic skill. Validate it against held-out cases and simpler baselines before registering it; preserve rollback and observe regressions. Never let generated code promote itself or modify its own authority. A future virtual world could expose perception and actions through structured APIs and provide a human-visible representation; it is optional, not required for cognitive experiments.
