# Go reference kit for devices

A dependency-free Go implementation of the [device contract](../../docs/DEVICE-CONTRACT.md): a runtime that runs many devices in one process, and four sample devices. Hosts adopt, adapt or ignore them; nothing here is mandatory.

**Scope:** trusted, cooperative devices only. The runtime recovers panics but cannot interrupt a device that blocks; untrusted or generated code needs a separate sandboxed process. `devrun` is a replay tool with a supervised `-live` test mode, not a deployment.

Requires Go 1.22+. No network, no model calls, no third-party modules.

```
cd devices/go
go test -race ./...
go run ./cmd/devrun -config host.example.json -start 0 -end 21600 < events.jsonl > out.jsonl
go run ./cmd/devbench -devices 10000 -events 1000000 -workers 2 -inbox 1048576
# restart-first: commit every 500 events, resume after a crash or reboot
go run ./cmd/devrun -config host.example.json -state ./state -checkpoint-every 500 -outbox ./esc.jsonl < events.jsonl
go run ./cmd/devrun -config host.example.json -state ./state -resume -checkpoint-every 500 -outbox ./esc.jsonl < events.jsonl
go run ./cmd/devoutbox -outbox ./esc.jsonl pending
# cross-language check against the Python package (from the repository root):
go build -o /tmp/devrun ./devices/go/cmd/devrun && python -I tests/cross/check_watchdog.py /tmp/devrun
```

## Contents

| Path | What |
|---|---|
| `device/` | Event type (same JSON schema as `noogenesis/events.py`), `Device` interface, `Manifest`, runtime |
| `samples/` | `watchdog` (absence → `data_gap`), `threshold` (single-event rule, the baseline), `rate` (N distinct signals in a window), `integrator` (leaky-integrator salience, port of `noogenesis/salience.py`) |
| `cmd/devrun` | JSON Lines in → events out. Replay: deterministic, ticks on the event clock from `-start` through `-end`, rejects out-of-order input. `-live`: wall-clock ticks. `-state`, `-resume`, `-checkpoint-every`, `-outbox` for restart-first operation; status report; write errors are fatal |
| `persist/` | Restart-first state: verified generations (device snapshots + input cursor + desired-state registry), fallback / fail-closed loading, durable escalation outbox |
| `cmd/devoutbox` | For consumers: list pending and expired escalations, acknowledge them |
| `cmd/devbench` | Throughput and memory for N devices × M events |
| `host.example.json` | Example host configuration |

All sample devices are `observe` or `advise`; none acts on anything.

## Runtime behaviour

- **Sync mode** (default in `devrun`): devices run in the caller's goroutine in a fixed order. Deterministic; use for replay and tests.
- **Async, one goroutine per device** (`workers: 0`): simplest isolation; fine up to a few thousand devices.
- **Async, worker pool** (`workers: N`): devices are plain structs owned by N worker goroutines. A device is still never called concurrently and sees its own observations in order.
- **Ordering and backpressure:** every device receives its events and ticks in submission order (event time never goes backwards because of priority). When a queue is full, an incoming ordinary observation is dropped and counted; nothing already queued is removed or reordered. Types listed in `critical_types` are never dropped: the producer waits for space. Barrier, snapshot and stop are control messages and are never dropped.
- **Producers and lifecycle:** `Dispatch`, `Tick`, `Barrier` and `SnapshotAll` are serialized internally and may be called from several goroutines; `Barrier` returns only after everything submitted before it was processed. States: `new` (sync) → `running` → `stopping` → `stopped`. `Stop` does not take the producer lock: it rejects new work, cancels producers blocked on a full queue, drains, and is bounded by `StopTimeout`; if a device never returns, the runtime becomes `failed` (terminal: replace the process).
- **Derived routing** (`max_hops`, sync mode only): device outputs are fed to other subscribed devices wave by wave, up to `max_hops` waves and `max_derived` deliveries in total (fan-out bound; suppressed deliveries are counted); a device never receives its own output, and recipients are de-duplicated. This is how heartbeat loss → `data_gap` → integrator escalation runs without any model. Async mode refuses `max_hops` rather than guess at ordering.
- **Failure containment:** panics in `Handle`, `Tick`, `Snapshot`, the factory, `Restore` during recovery, and the host's emit callback are recovered. A device is rebuilt from its last snapshot and disabled after `restart_limit` panics or a failed rebuild; a disabled device keeps its last good snapshot. `Stop` is bounded by `StopTimeout` and reports a device that never returns.
- **Sensitivity:** every derived event (gap, recovery, escalation) carries the most restrictive sensitivity of the events it was built from. Enforcing egress (what may leave the host) is the host's job; manifests are not a security boundary.
- **Event ids** are `<device>.<incarnation>-<n>`: stable across restarts with the same config, never reused after a config change.
- **Restart-first state:** `SnapshotAll` captures every stateful device at one consistent point (no producer can interleave; async queues are drained). `devrun -state` commits it with the input cursor as a verified generation; `-resume` restores it, falls back past a damaged generation or fails closed, refuses to resurrect retired devices, carries disabled devices' state, resets devices whose logic or config changed, and skips consumed input. See [docs/RESTART.md](../../docs/RESTART.md). Device ids must match `[A-Za-z0-9._-]{1,128}`; state files are 0600 and checksummed.
- **Manifests are validated** at construction: kind, version and safety class required; a device that subscribes to nothing and has no tick is rejected; a panicking `Manifest` or factory is an error, not a crash.
- **Bounded state:** stateful samples prune expired per-entity and per-key state every 1,024 events.

## Measurements

2 vCPU Intel Xeon @ 2.30 GHz, 8 GB RAM, Go 1.24.7, `GOMAXPROCS=2`. One `integrator` device per entity, 1,000,000 synthetic `minor_anomaly` events held in memory (no I/O, no JSON). Memory = heap + goroutine stacks after processing. Re-measured after the review fixes.

| Layout | Queue | Devices | Events/s | Memory | Dropped |
|---|---|---|---|---|---|
| goroutine per device | 1,024 | 1,000 | 1.11 M | 61 MB | 0 |
| goroutine per device | 64 | 10,000 | 0.49 M | 130 MB | 0 |
| 2 workers | 1,048,576 | 10,000 | 0.66 M | 149 MB | 0 |
| 2 workers | 65,536 | 100,000 | 0.35 M | 438 MB | 0 |
| sync | — | 10,000 | 0.41 M | 48 MB | 0 |
| sync | — | 100,000 | 0.26 M | 432 MB | 0 |

Idle memory is about 2.4 KB per device in sync or worker layouts (more with one goroutine and a large queue per device). Re-measured after the second review; the single-FIFO design recovered most of the throughput lost to the earlier two-lane version.

When nothing was dropped, escalation counts were identical across layouts (8,918 for 10,000 devices), a consistency check on the runtime.

Things learned while measuring:

- **Safety costs throughput.** The producer lock, separate lanes and contained callbacks cost roughly 20–30% compared with the first version. We kept them.
- **Queue size decides drops.** With 2 workers, 10,000 devices and a 65,536 queue, two runs dropped 20–22% of a 1M-event burst pushed as fast as possible; a larger queue dropped nothing. Drops are counted, never silent, but a host must size queues for its real burst rate and mark critical types.
- **Queues are allocated up front.** An early design passed events by value with a per-device queue of 1,024: about 228 KB per device. Passing pointers fixed it; prefer the worker pool for many devices.
- **JSON dominates real use.** `devrun` replays about 80,000–110,000 lines per second end-to-end; parsing and bookkeeping, not device logic, are the limit.

## Cross-check with the Python prototype

`tests/cross/check_watchdog.py` replays the 20 seeded fixtures from `noogenesis/synthetic.py` through `devrun` and requires the Go `watchdog` to emit exactly the same `data_gap` and `data_recovered` events as the Python `MissingDataDetector` — entity, time, `evidence_ref`, `dedup_key` and sensitivity. Current result: 200 events, 0 differences. CI runs it on every change. Both languages also parse `schema/golden/` identically.

## Restart-first tests

`cmd/devrun/restart_test.go` covers the acceptance criteria from the second review:

| Test | What it shows |
|---|---|
| `TestSIGKILLAtCommitBoundariesAndMidStream` | **Real OS kill.** The `devrun` binary runs as a child process and is killed with `SIGKILL` after the outbox append, after the generation write, after the commit record, and mid-stream (7 points); a fresh process resumes. Outputs (de-duplicated by key, re-emissions must have identical payloads), final device state and outbox all equal the uninterrupted reference. |
| `TestParentSIGKILLWhileRunning` | A live run killed from outside; the committed state is intact and the lock is free for the next process. |
| `TestCrashRestartEquivalence` | In-process injected stop at 17 points: full payload equality with the uninterrupted run; 19 re-emissions with identical payloads. |
| `TestConfigChangeDoesNotReuseEventIDs` | A config change starts a new producer incarnation; no outbox conflicts. |
| `TestSecondWriterIsRefused` | The state-directory lock refuses a second writer. |
| `TestTenHourOutageIsLabelledNotFabricated` | A 10-hour hole after a suspended run: `data_gap` per expected stream right after the last heartbeat, `data_recovered` on return, nothing emitted in between; escalations from before the hole are `expired` at the consumer. |
| `TestCorruptGenerationFallsBackAndOutboxStaysUnique` | Damaged newest generation: fall back along committed history, replay from the older cursor, no duplicate outbox entries, damaged generation number not reused. `persist` tests add: uncommitted generation between committed ones never selected, torn/corrupt/missing commit log, edited manifest, torn outbox tail + append, interior corruption, conflicts, limits, compaction. |
| `TestDesiredStateRetiredDisabledAndChanged` | Retired device refused on re-enable; disabled device's state carried and restored later; changed config resets state explicitly. |
| `TestConsumerUnavailableUsesOutbox` | Escalations accumulate for an absent consumer; pending/ack works. |
| `TestLiveResumeReportsDowntime` | Live resume after 10 h reports a `runtime_gap` with the downtime. |
| `TestStateDirectoryIsNotSilentlyReused` | Existing state without `-resume`, or different input against the cursor, is refused. |

## Writing a device

Implement `device.Device` (`Manifest`, `Handle`, `Tick`, `Snapshot`, `Restore`), register a constructor in `samples/samples.go` or in your own package, and add tests including a snapshot/restore round trip (see `TestSnapshotRestoreRoundTripAllKinds`). `Handle` must not block on I/O.
