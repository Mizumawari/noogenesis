# Restart-first operation

Status: implemented in the Go reference kit (`devices/go/persist`, `devrun`, `devoutbox`) and tested on synthetic replays. Not a deployment and not a reliability claim. Issue #5; reviews on PR #2 and #4.

## Principle

Suspension and restart are the normal lifecycle, not an exception. Agent sessions end, services are restarted, VMs are rebooted or replaced. Persistence therefore does not mean a process that never stops. It means that a **logical individual** can resume from durable external state:

- the approved desired configuration (which devices exist, their parameters, which are retired);
- every stateful device's snapshot;
- the input cursor that the snapshot corresponds to;
- pending work for consumers (the escalation outbox) and its acknowledgements.

Three lifecycles are kept separate: the **model or agent session** (may be absent for hours), the **device runtime process** (may be restarted at any time), and the **logical individual** (the committed state, which survives both).

Missing intervals are made explicit. A system that was not running must not claim to have observed anything during that time.

## Generations

A host commits a *generation*: one directory with every stateful device's snapshot and a manifest holding the input cursor, the device registry (kind, version, config hash, enabled/disabled) and the set of retired ids. The generation becomes current only when the `CURRENT` pointer file is atomically replaced, so device state and cursor always move together.

```
state/
  CURRENT            -> "gen-0000000007"
  gen-0000000006/    previous good generation (kept)
  gen-0000000007/
    manifest.json    cursor, devices, retired, restarts, outbox sequence
    wd.state         0600, SHA-256 recorded in the manifest
    sal.state
```

- Every file is written to a new file, fsynced, and the generation directory renamed into place before the pointer moves. A crash at any point leaves the previous generation current.
- Loading verifies every checksum. A damaged newest generation is skipped and reported; the previous good one is used (`fell_back`). If no generation verifies, startup **fails closed**.
- New generations never reuse a number that exists on disk, even a damaged one.
- Retained: the newest `-keep` (default 3) committed generations.

## Restore sequence (`devrun -state DIR -resume`)

1. Load and verify the newest good generation (or report fallback / fail closed).
2. Apply the desired state from the current config:
   - **retired** ids are sticky: a config that enables a retired id is refused (“use a new id”);
   - **disabled** devices are not run, but their state is carried forward unchanged;
   - an enabled device whose kind, version or config hash changed starts fresh, and the reset is reported; state is never restored into different logic.
3. Restore device state, then skip the input up to the cursor, checking that the event at the cursor has the recorded id and source (different input is refused).
4. Continue. Ticks resume from the recorded tick grid, so gaps in the input are detected by the watchdogs.
5. Commit every `-checkpoint-every` events and at the end.

Output emitted after the last commit is emitted again after a crash, with the **same ids** (at-least-once). Consumers de-duplicate by `(source, id)`. Exactly-once across external systems is not promised.

## Gaps and staleness

- **Replay:** a hole in the input (for example ten hours without events) is detected by the watchdogs as `data_gap` per expected stream and closed by `data_recovered`; nothing is emitted for the time in between.
- **Live:** on resume, the time since the last committed tick is reported as a `runtime_gap` event (`tags: health, not_observed`, `evidence_ref: from=…;to=…;downtime_seconds=…`).
- **Stale work:** escalations carry a TTL (default 900 s). The outbox reports entries past their TTL as `expired`; they must not be acted on as if current.

## Consumers that are not always available

`-outbox FILE` appends every escalation to a durable, de-duplicated outbox before each commit. A consumer — a local model, an agent session that runs once an hour, a person — runs `devoutbox -outbox FILE pending` on its next invocation, handles what is live, and acknowledges with `devoutbox -outbox FILE ack KEY…`. Devices and health keep running where the host runs, whether or not any model is available.

## Supervision

`devrun` writes a status document at the end of each run (`-health`): the restore report (generation, fallback, restored/reset/carried/retired devices, skipped events, restarts, downtime) and per-device health:

| Field | Meaning |
|---|---|
| `received` / `last_received` | events delivered to the device |
| `handled` / `last_ok` | events and ticks processed **successfully**; this, not a heartbeat, shows progress |
| `last_output` | last time the device emitted something |
| `dropped`, `queued`, `panics`, `last_error` | backpressure and failures |

An external monitor in a different failure domain should alert on `last_ok` age, a run that never starts, repeated fallback, and repeated restarts.

## Host patterns (examples, not requirements)

**Persistent VM.** Run under the host's own service manager so it starts on boot and after failure, with back-off:

```ini
# example only — adapt paths; not installed by this project
[Service]
ExecStart=/opt/noogenesis/devrun -config /etc/noogenesis/host.json -state /var/lib/noogenesis/state \
          -resume -checkpoint-every 500 -outbox /var/lib/noogenesis/outbox.jsonl -live -tick 15
Restart=on-failure
RestartSec=5
StartLimitIntervalSec=300
StartLimitBurst=5
```

The first start uses the same command without `-resume` (or with an empty state directory). For user-level units, enable lingering so they start without a login.

**Ephemeral agent or scheduled job.** No process runs between invocations. Each invocation runs `devrun -state … -resume` over the input that accumulated since the last cursor, commits, and exits; then reads the outbox. Downtime between invocations is reported, not hidden.

## Limits

- The in-process runtime assumes trusted, cooperative devices. A device that blocks forever makes `Stop` fail (`state: failed`); the process must be replaced.
- Queued, uncommitted work is volatile: a crash loses it, and replay from the cursor reproduces it.
- No lease or fencing between two hosts writing the same state directory; run one writer per directory.
- Derived routing between devices is synchronous-mode only.
