# Resident VPS adoption (experimental)
This host wrapper reuses Go devrun and persist; it does not implement a second runtime. No network, model calls, remote actions, trading, or private configuration. A host chooses whether to adopt. Intended for small Linux VPS, not yet validated on a real VPS.

## Why bounded live sessions?
Current devrun live mode ends at EOF, writes health only on exit, checkpoints by input count, and holds the outbox writer lock for its lifetime. The wrapper feeds local probes every 15s, checkpoints each event, closes stdin after 60s and waits for a clean exit. systemd starts a fresh session after 10s. This yields regular health files and a short opportunity for outbox consumers to acquire the lock. This is a transitional host, not a lossless network event consumer. Planned gaps between sessions are not proof of continuous observation. Existing runtime_gap semantics report unobserved periods. Probe events are sampled, not replayed after crash; a lost sample is not reconstructed. No external input accepted.

## Install explicitly after review
Build from a pinned reviewed checkout, Go 1.22+ and Python 3.11+:
```sh
cd devices/go
go test ./...
go build -o ../../bin/devrun ./cmd/devrun
go build -o ../../bin/devoutbox ./cmd/devoutbox
```
Create bin directory first; keep checkout and binaries root-owned, readable by the service user. Place reviewed checkout at /opt/noogenesis. Create unprivileged system user/group noogenesis, /etc/noogenesis directory, copy host.json and probes.example.json to /etc/noogenesis/host.json and /etc/noogenesis/probes.json. Set root ownership and 0644 for configs (no secrets). Copy service to /etc/systemd/system; systemctl daemon-reload; systemctl enable --now noogenesis-resident only after local smoke test.
Default monitors local memory/disk and its own sampling heartbeat. Optional paths are explicit allowlisted files with id, absolute path and max_age_seconds; grant only read/traverse permissions. File freshness is not proof of data quality. Do not grant broad access to other service state. Prefer a sanitized health export from each service. No probes of external hosts by default.
 
## Operate
- systemctl status noogenesis-resident; journalctl -u noogenesis-resident
- health.json in /var/lib/noogenesis-resident updated on successful session exit; external monitor should check file freshness (e.g. >180s), service state and rejection/conflict counters. Never infer the VPS is alive just because last health was OK.
- Run devoutbox -outbox /var/lib/noogenesis-resident/escalations.jsonl pending as service user. Ack only after handling; retry lock contention or stop service briefly for maintenance. Never ack as validation. Do not send internal events externally without host egress policy.
- State generations and outbox survive reboot. A damaged state fails closed using existing runtime semantics. Do not delete state to force startup. Stop service before backing up/restoring or compacting. Monitor commit log, outbox and journal growth; 64 MiB state guard stops a session, not a strict filesystem quota. Outbox limit 2000; rejected/conflicting entries signal degraded operation and are not guaranteed recoverable. No automatic deletion.
- 128 MiB memory and 20% of one CPU are initial limits, not measured requirements. Check alongside other workloads. Journal retention is host policy. No model quota used.
- Uninstall: disable --now service; remove unit, daemon-reload; preserve state/config unless explicitly authorized.
 
## Acceptance before production
Run Python tests and Go tests, systemd-analyze verify unit, smoke test multiple sessions on a scratch directory. Check health freshness, outbox pending/ack, stale-file and recovery observation, kill/restart and actual reboot. Compare state generations, log growth, RSS and CPU over 24h. Verify no unintended runtime gaps from scheduling, and no other workload impacted. The runtime's existing watchdog does not independently monitor its own host while that host is down; use external monitor.
 
## Boundaries
agent-infrastructure may consume sanitized health and provide transport; external collectors own raw source data; separate private workspaces own domain strategy; noogenesis owns generic device logic and cognition. No agent-infrastructure API integration in this initial host. Do not copy private tokens, addresses, or live state into the repo.
