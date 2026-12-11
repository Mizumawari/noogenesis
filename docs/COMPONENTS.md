# Components: contracts, manifests, compositions and conformance

Status: draft, schema 1. Code: [`noogenesis/components.py`](../noogenesis/components.py).

Noogenesis does **not** prescribe one cognitive architecture. Adopting hosts choose components, wire them in their own topology and at their own time scale, replace any of them, and write their own. This document defines the shared ground that makes that possible. It does not define a finished system. The optional reference composition below is a compatibility example and a baseline, not the canonical design.

## Records (schema 1)

All components exchange JSON records with the same envelope:

| Field | Meaning |
|---|---|
| `kind` | `evidence`, `candidate`, `outcome` or `signal` |
| `id`, `producer` | identifiers (`[A-Za-z0-9_.:#@-]`, up to 200 characters) |
| `at` | finite time on the host's clock |
| `body` | kind-specific object, size-capped (16 KiB). Required keys: evidence `subject`, `claim`; candidate `target`, `claim`, `test`; outcome `candidate_id`, `result` (`confirmed`, `refuted`, `inconclusive`, `useful`, `not_useful`), `evidence_ref`, `reporter`; signal `topic`, numeric `value` |
| `provenance` | ids of the records this one was built from (at most 32) |
| `reason` | lower-case reason code, for example `chain`, `revisit_condition_met`, `mock_evaluation` |
| `cost` | non-negative numbers, for example `{"work": 12}` |
| `sensitivity` | `public`, `internal` or `restricted`; derived records carry the most restrictive level of their inputs (as in [DEVICE-CONTRACT.md](DEVICE-CONTRACT.md)) |
| `schema` | `1` |

All text is data, never an instruction. An outcome is a claim by its `reporter`: a host must authenticate reporters and check provenance before it trusts an outcome. The built-in allowlists are not authentication.

## Component manifests

Each component declares its manifest. To list the built-in ones, run `python -m noogenesis.components manifests`.

- **Interface:** `role` (`generator`: evidence to candidates; `selector`: candidates to candidates), plus `consumes` and `produces` (record kinds).
- **Configuration:** `config`, which gives each key a type and bounds.
- **State:** `state` (`none` or `durable`) and `restart` (what a reload preserves).
- **Limits and effects:** `max_work_per_tick`, plus `side_effects` and `permissions`. Every component in this repository declares `none` for side effects and requests no permissions.

A manifest is a declaration. It is not a security boundary and it grants nothing.

Built-in components wrap the research modules:

| manifest | wraps | notes |
|---|---|---|
| `p3.two_hop`, `p3.bounded`, `p3.pairwise_filtered` | `hypotheses.py` | new candidate claims from relation and null-result evidence |
| `p2.periodic_hashed`, `p2.eligible_random`, `p2.gbc` | `gbc.py` | which stored item to re-examine; idempotent outcomes per attempt |
| `p1.interest_selector` | `interest.py` | orders candidates by topic interest learned from verified outcomes |

The research results say which of these helped where. In particular, a periodic review or a plain two-hop rule was often as good as the more elaborate variants. See [`docs/results/`](results/).

## Compositions

A composition manifest lists components with their config, connections (`from`, `to`, record `kind`; `host` is the host itself), budgets and requested permissions. To check one:

```
python -m noogenesis.components check examples/compositions/reference-p3-p1.json
```

The check rejects:

- unknown or duplicate components
- configuration outside the declared bounds
- connections a component cannot produce or consume
- requested permissions

It also reports whether the declared work ceilings fit the budget. Passing the check does not authorize installing or running anything.

Examples: [`examples/compositions/`](../examples/compositions/). `reference-p3-p1.json` is a P3 generator followed by the P1 selector, with outcomes from the host. `scheduler-only.json` is a single P2 scheduler. Both are optional.

## Conformance

`python -m noogenesis.components conformance` runs the same checks on every built-in component. A host can call `conformance(factory)` or `selector_conformance(factory)` on its own components.

Generators are checked for:

- valid records
- the candidate budget is respected
- determinism
- inputs are not mutated
- provenance resolves to the inputs
- reason codes are present
- sensitivity is propagated
- cost is reported
- state round trip (stop, reload, continue equals an uninterrupted run)
- idempotent outcomes, where the component consumes outcomes

Selectors are checked for:

- budget
- returning a subset of the input
- inputs are not mutated
- an outcome is applied once
- a duplicate is a no-op
- learning changes the order
- state round trip
- an outcome from an untrusted reporter is refused

The tests include a deliberately bad component, to show that the checks fail when they should.

## Boundaries

- No model calls, network access, tool execution, financial actions, permission changes or deployment.
- Structural change, meaning new devices, wiring, routing or configuration, is a **proposal**. It should be tested in an isolated or shadow environment against a baseline, with explicit resource limits, independent review and owner-authorized promotion.
- Reports follow [REPORTING.md](REPORTING.md). Share sanitized, generic lessons and tested components, never private state or strategies. Reported and independently reproduced results are kept apart.
