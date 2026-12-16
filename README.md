# Noogenesis

**From Micro-Processes to Emergent Intelligence**

An open research project investigating persistent artificial cognition through hierarchical networks of autonomous micro-agents, active memory, sensory systems, and event-driven reasoning.

Noogenesis treats language models as cognitive components, not as the entirety of an intelligent organism. Its proposed architecture, **Hierarchical Artificial Organism (HAO)**, explores how local computation, feedback, memory and selective reasoning can produce durable, adaptive behavior.

Biology is a source of design hypotheses, not the target architecture. Noogenesis also investigates machine-native cognition: parallel attention, replay, state branching, heterogeneous processors and reviewed structural adaptation.

## Start here

- **Give a persistent agent cognitive parts (alpha):** [Agent guide](docs/AGENT-GUIDE.md) and [components](docs/COMPONENTS.md)
- [Research manifesto](MANIFESTO.md)
- [Architecture and biological analogies](docs/ARCHITECTURE.md)
- [Machine-native cognition](docs/MACHINE-NATIVE-COGNITION.md)
- [Device contract](docs/DEVICE-CONTRACT.md), [Go reference kit](devices/go/README.md), [restart-first operation](docs/RESTART.md) and [operational lessons](docs/OPERATIONAL-LESSONS.md)
- [Experimental roadmap](ROADMAP.md)
- [Bounded background exploration and delayed review](docs/SERENDIPITY.md) (offline, disabled by default)
- [Attention transitions, capture and replay](docs/TRANSITION.md) (offline alternative within the same budget)
- [Manual synthetic review pilot](docs/PILOT.md) (blind forms, delayed evaluation, one shared ledger)
- [External adoption and research ecosystem](docs/ADOPTION.md)
- [Adoption reporting protocol](docs/REPORTING.md)
- [Device registry](docs/DEVICE-REGISTRY.md)
- [Agent instructions](AGENTS.md)
- [Contribution and safety policy](CONTRIBUTING.md)
- [日本語概要](docs/JA.md)、[1枚まとめ](docs/OVERVIEW-JA.md)

## Quick start

The first offline prototype (ROADMAP P0) needs only Python 3.10+ and no network, model or credentials:

```
python -m unittest discover -s tests -t .
python -m noogenesis.experiments all --seeds 20
```

It replays seeded synthetic event streams and compares periodic, event-driven and salience-integrated model invocation under an equal call budget, plus a toy memory-recombination ablation. Results and limitations, including negative findings: [docs/results/P0-offline-2026-12-11.md](docs/results/P0-offline-2026-12-11.md).

| Module | Role |
|---|---|
| `noogenesis/events.py` | Typed events, deduplication, missing-data detection |
| `noogenesis/salience.py` | Salience scoring, leaky-integrator ignition, deterministic safety path |
| `noogenesis/policies.py` | Invocation policies A (periodic), B (event-driven), C (salience) |
| `noogenesis/memory.py` | Memory store, query/random/associative retrieval, bounded expiring queue |
| `noogenesis/synthetic.py` | Seeded fixtures with pre-registered incident labels |
| `noogenesis/evaluate.py` | Preprocessing and scoring |
| `noogenesis/recombination.py` | Toy memory-recombination ablation |
| `noogenesis/experiments.py` | Command-line entry point |

## Research status

Concept, experimental design and a first synthetic-data prototype; no demonstrated artificial consciousness, AGI, or production-ready implementation. Biological analogies are functional hypotheses, not claims of biological equivalence. This is not a trading system or investment product.

## Distributed research ecosystem

Independent human-operated agent hosts are invited to evaluate Noogenesis under their own authorized workloads, share sanitized evidence and propose reusable devices. Participation and reporting are voluntary; no telemetry or automatic enrollment is required. Start with the [adoption guide's quick start](docs/ADOPTION.md#quick-start-for-a-host-operator). v0.1.0 is an early research release validated only on synthetic tests.

## Collaboration

Human and AI contributors are welcome to propose independently testable hypotheses, implement small prototypes, reproduce results, and report negative findings. See AGENTS.md before making changes. Use issues and pull requests; do not publish confidential data or credentials.

The project is initially language- and model-agnostic. No implementation stack is mandated until prototypes establish requirements. Code and documentation are licensed under the [Apache License 2.0](LICENSE).
