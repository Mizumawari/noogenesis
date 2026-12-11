# Components: payloads, manifests, registry, compositions and conformance (schema 2)

Code: [`noogenesis/components.py`](../noogenesis/components.py). The runtime that uses it is [`noogenesis/agent.py`](../noogenesis/agent.py) ([AGENT-GUIDE.md](AGENT-GUIDE.md)).

Noogenesis does **not** prescribe a cognitive architecture. Hosts compose the parts they want, replace any of them and write their own. The runtime owns identity, provenance, sensitivity, idempotency, persistence and budgets, so that components stay small.

## Protocol

- **Generator:** `propose(view, budget, tick)` returns a list of proposals. It works from stored evidence and needs no new event.
- **Selector:** `select(proposals, budget, tick)` returns a subset of its input.
- **Both:** `observe(proposal, outcome)`, `state()` (JSON), `load(state)` and `last_work()`.

A proposal is `{target, claim, test, reason, provenance: [evidence ids], body}`. The runtime then:

- assigns ids (`agent.instance.tTICK.component.N`)
- checks the shape, a lower-case reason code, size limits, and that provenance resolves to stored evidence
- derives sensitivity as the most restrictive level among the provenance

A component's output is never trusted for ids, sensitivity or time.

Outcomes reach a component only through the runtime, after HMAC verification and once per proposal. Dispositions:

- `verified`, `rejected` or `inconclusive` (submitted by the host)
- `expired` (the proposal lifetime passed)
- `not_selected` (a selector handed the candidate back to its generator)

## Evidence payloads

| Type | Required fields |
|---|---|
| `relation` | `a`, `b`, `ctx` (identifiers), `sign` ±1, optional `strength` in [0, 1] |
| `null_result` | `a`, `c`, `ctx` |
| `item` | `item_kind` (question, contradiction, failed_hypothesis) plus optional typed revisit fields |
| `note` | no extra fields |
| extensions | `x-<namespace>/<name>@<version>`, validated generically (size, finite numbers, depth) |

## Manifests and registry

A manifest declares the following:

| Field | What it declares |
|---|---|
| `name`, `version` | identity, with a semantic version |
| `role` | generator or selector |
| `consumes` | the payload types it reads |
| `capabilities` | `deterministic`, `learns_from_outcomes`, `durable_state`, `requeues_unselected` |
| `config` | each key with type, min, max and default |
| `max_work_per_tick` | the work ceiling the runtime enforces per tick |
| `state` | `none` or `durable` |
| `side_effects` | must be `none` |

The registry is explicit: the built-ins plus files the owner registers. Nothing is discovered, downloaded or installed. A manifest grants nothing.

Built-ins: `p3-two-hop`, `p3-bounded`, `p2-periodic`, `p2-eligible`, `p1-interest`. The results in [`results/`](results/) show where each one helped, or did not.

## Compositions

```
{"schema": 2, "name": ..., "components": [{"id", "component": "name@version", "config", "enabled"}],
 "budgets": {"candidates_per_tick", "max_pending", "max_evidence", "work_per_tick",
             "proposal_ttl", "max_state_bytes"}, "permissions": []}
```

Enabled generators run first, then enabled selectors in order. Feedback is asynchronous, through outcomes; there are no other edges and no cycles. A composition is not admissible if any of these hold:

- a component is unknown, duplicated or uses a reserved id
- a config value is out of bounds
- no generator is enabled
- the declared work exceeds the budget
- it requests any permission

## Conformance

`conformance(registry, ref, config, fixture)` runs checks by role and returns `mandatory`, `optional` and `failures`. It never raises because of the component under test.

Mandatory checks for generators:

- output shape
- budget, including zero budget
- empty input
- no input mutation
- provenance resolves
- work reported
- state round trip

Mandatory checks for selectors:

- budget, including zero budget
- empty input
- returns a subset
- no input mutation
- state round trip

Optional checks run only for the declared capabilities: `deterministic` and `learns_from_outcomes`. A static selector passes the mandatory set. The tests include broken components that fail it.
