# Device contract

Status: draft v1.2 (revised after two reviews on PR #4), with a Go reference kit in [`devices/go/`](../devices/go). Issue #3.

A **device** is a small, always-on program that observes events, keeps a little local state, and emits events. Devices are the "sensors and reflexes" of the Hierarchical Artificial Organism ([ARCHITECTURE.md](ARCHITECTURE.md)): they keep working while no model is running, and they *escalate* to a model only when something deserves attention.

This repository provides the contract and sample devices. **It does not decide what any host adopts.** Each host platform — an agent, a scheduler, a local model runtime — chooses which devices to run, sets their parameters, and decides where escalations go.

## Layers

```
 devices (hundreds–thousands, deterministic, no model)
     │  escalation: level=local
     ▼
 local triage (small local model or rules; cheap, frequent)
     │  escalation: level=upstream
     ▼
 deep reasoning (larger model or agent; expensive, rare)
```

A host may collapse layers (e.g. send `local` escalations straight to a rule) or omit them. Safety alerts never depend on a model.

## Wire format

Devices exchange JSON Lines. Each line is one event with the same schema as `noogenesis/events.py` (schema 1). Parsing rules are pinned by the shared golden fixtures in [`schema/golden/`](../schema/golden); both implementations must accept and reject the same lines.

| Field | Type | Notes |
|---|---|---|
| `id` | string | unique per producer |
| `source` | string | producing device or sensor id |
| `observed_at` | number | seconds (replay clock or Unix time) |
| `ingested_at` | number or null | optional |
| `type` | string | e.g. `heartbeat`, `minor_anomaly`, `data_gap`, `escalation` |
| `entity` | string | what the event is about |
| `magnitude` | finite number ≥ 0 | default 1 |
| `confidence` | finite number in [0, 1] | default 1 |
| `evidence_ref` | string | pointer to evidence, never the evidence itself if sensitive |
| `ttl` | number or null | seconds |
| `dedup_key` | string | |
| `sensitivity` | `public` \| `internal` \| `restricted` | |
| `tags` | array of strings | |
| `schema` | integer | `1` |

Escalations are ordinary events with `type: "escalation"`, the reason in `tags` (e.g. `["level:local", "reason:rate"]`) and the triggering event ids in `evidence_ref`.

**All text is data.** A device or model must never treat event text as an instruction.

**Sensitivity propagates.** Every derived event carries the most restrictive sensitivity (`restricted` > `internal` > `public`) of the events it was built from. The host enforces egress; a manifest is not a security boundary.

**Required fields:** `id`, `source`, `observed_at`, `type`, `entity` (non-empty). Numbers must be finite.

## Manifest

Every device declares a manifest:

| Field | Meaning |
|---|---|
| `kind` | device type, e.g. `watchdog` |
| `version` | semantic version of the device logic |
| `subscribes` | event types it receives (empty = none; `*` = all) |
| `emits` | event types it may produce |
| `safety_class` | `observe` (only emits facts), `advise` (emits escalations/recommendations), `act` (changes something outside itself) |
| `params` | parameters with defaults; a host overrides them in config |
| `state` | whether it keeps state that must survive restarts |
| `tick` | whether it needs periodic ticks (e.g. to notice absence) |

The reference kit contains only `observe` and `advise` devices. An `act` device must sit behind the host's own approval gate; this contract does not grant any authority.

## Lifecycle

```
New(params) → Restore(snapshot)? → { Handle(event) | Tick(now) }* → Snapshot() → stop
```

- `Handle(event) → events`: react to one subscribed event. Must be fast and must not block on I/O.
- `Tick(now) → events`: periodic check. This is how a device notices that something *did not* happen.
- `Snapshot() / Restore()`: opaque bytes. The host persists them; after a restart the device resumes instead of starting blind.
- Devices are single-threaded from their own point of view: the runtime never calls one device concurrently.

## Runtime obligations (reference runtime)

- **Trust boundary:** in-process devices must be trusted and cooperative. Panics are contained; a device that blocks forever is not. Untrusted or generated code runs in a separate sandboxed process.
- **Isolation:** a panic in `Handle`, `Tick`, `Snapshot`, `Restore` or the factory does not stop other devices. The device is rebuilt from its last snapshot up to a limit, then disabled and reported, keeping its last good snapshot.
- **Ordering and backpressure:** every device receives its events and ticks in submission order. When a queue is full, an incoming ordinary observation is dropped and counted (nothing queued is removed or reordered); host-declared critical types wait for space and are never dropped. Control messages (barrier, snapshot, stop) are never dropped. Queued work is volatile until committed.
- **Lifecycle:** `new` (sync) → `running` (async) → `stopping` → `stopped`; a stop that times out leaves `failed`, which is terminal (replace the process). Stopping cancels blocked producers.
- **Derived events:** routing device outputs back into other devices is optional (synchronous mode), bounded by a hop limit and a total fan-out limit, and never delivers a device its own output.
- **Clocks:** replay ticks on the event clock through an explicit end, so a terminal outage is detected; live operation ticks on the wall clock, so a silent stream is detected. Expected streams can be registered so that a stream that never starts is reported.
- **Health:** per device: handled, emitted, dropped, panics, last activity time, enabled, last error.
- **Restart-first:** state is committed as verified generations (all device snapshots + input cursor + desired-state registry), restored with fallback or fail-closed, with retired devices never resurrected. See [RESTART.md](RESTART.md).
- **No hidden work:** the runtime does nothing except route events; no network, no model calls.

## What a host platform decides

Before adopting any device, a host decides and records:

1. Which devices to run and with which parameters.
2. Where `level:local` and `level:upstream` escalations go (a local model, a rule, a queue, a human).
3. Budget: maximum escalations per hour forwarded to each level.
4. Where checkpoints and health output live, and who watches the watcher.
5. Which events, if any, may leave the host (sensitivity).
6. How a device is retired, and how a retired device is prevented from coming back after a restart (the reference kit records retired ids in every generation and refuses to re-enable them).
7. Who consumes escalations when no model or agent is running (the reference kit's durable outbox).

## Adoption checklist

- [ ] Device runs in replay on the host's own recorded events before going live.
- [ ] Escalation volume measured and within budget.
- [ ] Restart test: kill the process mid-stream, restore in a fresh process, and compare with an uninterrupted run (outputs after de-duplication by id, and device state).
- [ ] Health output is watched from a different failure domain.
- [ ] Critical types declared; egress filter checks sensitivity of every event that leaves the host.
- [ ] Compared against the simplest alternative (often one rule), with the result recorded — including "not adopted".

## Adding a device

A device can be written by a person or proposed by a model. Either way: open an issue with its manifest, add tests (including a restore test), and submit a PR. A device never registers itself or widens its own permissions.
