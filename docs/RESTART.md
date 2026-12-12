# Restart-first operation

Status: implemented in the Go reference kit (`devices/go/persist`, `devrun`, `devoutbox`) and tested on synthetic replays, including real `SIGKILL` of a local `devrun` process at controlled commit stages and from outside. Not a deployment, not a power-loss test, and not an operational reliability claim. Issue #5; reviews on PR #2 and #4.

## Principle

Suspension and restart are the normal lifecycle, not an exception. Agent sessions end, services are restarted, VMs are rebooted or replaced. Persistence therefore does not mean a process that never stops. It means that a **logical individual** can resume from durable external state:

- the approved desired configuration (which devices exist, their parameters, which are retired);
- every stateful device's snapshot;
- the input cursor that the snapshot corresponds to;
- pending work for consumers (the escalation outbox) and its acknowledgements.

Three lifecycles are kept separate: the **model or agent session** (may be absent for hours), the **device runtime process** (may be restarted at any time), and the **logical individual** (the committed state, which survives both).

Missing intervals are made explicit. A system that was not running must not claim to have observed anything during that time.

## Generations

A host commits a *generation*: one directory with every stateful device's snapshot and a manifest holding the input cursor, the device registry (kind, version, config hash, enabled/disabled) and the set of retired ids. A generation is **committed** only when a record naming it and the SHA-256 of its manifest is appended and fsynced to the `COMMITS` log. The log is the single source of truth.

```
state/
  LOCK               single-writer lock (flock), released by the kernel on any exit
  COMMITS            {"generation":7,"manifest_sha256":"…","previous":6}\n per commit
  gen-0000000006/    previous committed generation (kept)
  gen-0000000007/
    manifest.json    cursor, devices, retired, restarts, outbox sequence
    wd.state         0600, SHA-256 recorded in the manifest
```

- Commit order: flush output already emitted → append escalations to the outbox → write the generation directory (files and directories fsynced, then renamed into place) → append the commit record. A crash at any stage leaves the last committed generation intact; a generation written but never committed is never selected.
- Loading considers only committed generations, newest first, and verifies the manifest checksum against the commit record and every state file against the manifest. A damaged newest generation is skipped and reported (`fell_back`); fallback follows the committed history only.
- **Fail closed** when: no committed generation verifies; the commit log has a malformed interior line; generation directories exist without any commit log. An incomplete final commit record (torn write) is ignored as not committed, reported, and quarantined before the next append.
- New generations never reuse a number that exists on disk or in the log.
- One writer per state directory on a host: `devrun` takes `LOCK` (non-blocking); a second writer is refused. There is no fencing between hosts; run one writer per directory.
- fsync errors are returned, but power-loss behaviour depends on the filesystem and was not tested.

## Restore sequence (`devrun -state DIR -resume`)

1. Load and verify the newest good generation (or report fallback / fail closed).
2. Apply the desired state from the current config:
   - **retired** ids are sticky: a config that enables a retired id is refused (“use a new id”);
   - **disabled** devices are not run, but their state is carried forward unchanged;
   - an enabled device whose kind, version or config hash changed starts fresh, and the reset is reported; state is never restored into different logic.
3. Restore device state, then skip the input up to the cursor, checking that the event at the cursor has the recorded id and source (different input is refused).
4. Continue. Ticks resume from the recorded tick grid, so gaps in the input are detected by the watchdogs.
5. Commit every `-checkpoint-every` events and at the end.

Output emitted after the last commit is emitted again after a crash, with the **same ids and identical payloads** (at-least-once). Output up to a commit is flushed to stdout before the commit, so nothing that a replay will skip is lost. Consumers de-duplicate by `(source, id)`. Exactly-once across external systems is not promised.

Event ids include the producer's **incarnation** (`<device>.<config-hash>-<n>`): ids are stable across restarts with the same configuration, and a configuration change (which resets the device) can never reuse an earlier id.

## Gaps and staleness

- **Replay:** a hole in the input (for example ten hours without events) is detected by the watchdogs as `data_gap` per expected stream and closed by `data_recovered`; nothing is emitted for the time in between.
- **Live:** on resume, the time since the last committed tick is reported as a `runtime_gap` event (`tags: health, not_observed`, `evidence_ref: from=…;to=…;downtime_seconds=…`).
- **Stale work:** escalations carry a TTL (default 900 s). The outbox reports entries past their TTL as `expired`; they must not be acted on as if current.

## Consumers that are not always available

`-outbox FILE` appends every escalation to a durable outbox before each commit. A consumer — a local model, an agent session that runs once an hour, a person — runs `devoutbox -outbox FILE pending` on its next invocation, handles what is live, and acknowledges with `devoutbox -outbox FILE ack KEY…`. Devices and health keep running where the host runs, whether or not any model is available.

- Keys are an unambiguous JSON tuple `["source","id"]`. A repeated key with an identical payload is a duplicate (skipped); with a different payload it is a **conflict**: not appended, written to `FILE.conflicts`, counted in the run report.
- A torn final line is quarantined before the next write; a malformed interior line is an error, never skipped.
- `-outbox-limit N` rejects escalations beyond N pending (counted). `devoutbox compact -now T -horizon H` drops acknowledged or expired entries older than the idempotency horizon; a replay older than the horizon could re-add them, so choose a horizon longer than any input a host may replay.
- Two lock files. `FILE.producer.lock` is held by `devrun` for its whole lifetime (taken without waiting; a second producer on the same outbox is refused even with a different `-state` directory) and is never taken by `devoutbox`. `FILE.lock` is per operation: `devrun` holds it only around each append and `ack`/`compact` only for their own write, so a consumer can **ack** while a live producer runs. A contended operation waits briefly (`devrun` up to 10 s; `devoutbox -lock-wait`, default 10 s) and never starts an attempt after its deadline.
- **`compact` keeps `seq` monotonic.** The next `seq` is derived from the highest `seq` in the file, so `compact` always keeps the highest-`seq` entry even when it is droppable (reported as `kept_for_seq`). Without this, compacting away the newest entries let later appends reuse lower `seq` values, both under a live producer and across a stop/compact/restart. With it, `compact` is safe while `devrun` runs: append and compact are serialised by `FILE.lock`, and `devrun` keeps no outbox state in memory. `seq` is still an ordering hint, not an identity (keys are), and the manifest's `outbox_seq` is recorded for reporting only and is not read on restore.
- An **ack means delivery was handled, not that anything was validated.** The outbox is a queue, not memory or cognition; persistent questions and outcomes are separate future work (#5).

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
- Single-writer is enforced per host (local lock); no lease or fencing between hosts.
- Evidence: in-process injected crashes (17 points) and real `SIGKILL` of a child process at 7 points across commit stages and mid-stream, plus an external `SIGKILL` of a live run. Synthetic inputs only; no real ten-hour run, no power loss, no service-manager boot test.
- Derived routing between devices is synchronous-mode only.
