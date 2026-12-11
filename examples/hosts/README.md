# Example host configurations

Starting points, not recommendations. Replace stream names, event types and thresholds with your own, and compare against your existing baseline before keeping anything.

| File | For |
|---|---|
| `minimal-health.json` | Any host: missing heartbeats (including streams that never start) and single strong events. |
| `research-signals.json` | Hosts with a stream of anomaly-like events: adds the distinct-signal rate rule; the salience integrator is included but `disabled` (enable it only if it beats the rule on your replay). |

Fields are documented in [docs/DEVICE-CONTRACT.md](../../docs/DEVICE-CONTRACT.md) and [devices/go/README.md](../../devices/go/README.md). Keys starting with `_` are ignored. Device ids become file names: `[A-Za-z0-9._-]`. Changing a device's parameters starts a new incarnation and resets its state (reported on resume); retiring an id is permanent.

## Agent runtime hosts

| File | For |
|---|---|
| `agent-loop.sh` + `noogenesis-agent.service` | A persistent VM: a supervisor restarts the loop; each tick is one transaction, so restarts and suspensions resume from the last committed tick. |
| (no file) ephemeral host | Run `python -m noogenesis.agent tick --until N --root R --agent A` when invoked (for example from a scheduled job or at session start). Time does not pass while nothing runs; the agent reports the ticks it actually ran, never fictitious uptime. |

See [docs/AGENT-GUIDE.md](../../docs/AGENT-GUIDE.md).
