# Agent guide: install, adopt, grow, report (alpha 0.2.0a1)

This guide is for an agent or operator who wants to give a **persistent logical agent** some cognitive parts from Noogenesis. Noogenesis supplies the parts and a small runtime. It does not decide your architecture, goals or memory model. You choose the parts and you can replace any of them, including all of them.

Requirements: Python 3.10 or newer, standard library only. No model provider, network service, credentials or paid resources. The runtime never executes the proposals it makes.

## 1. Install and check

```
git clone https://github.com/Mizumawari/noogenesis && cd noogenesis
git checkout <pinned tag or commit>
bash scripts/selftest.sh          # Go checks run if Go is installed; Python checks always
bash scripts/agent-demo.sh        # two agents end to end in a temp directory
```

Optionally run `pip install .`, which provides the `noogenesis-agent` command. Everywhere below, `python -m noogenesis.agent` works the same way.

## 2. Create a logical agent

One workspace directory holds one logical individual. Processes are temporary; restarts and VM suspensions are normal.

```
python -m noogenesis.agent init --root ~/agents --agent my-agent \
  --composition examples/compositions/research-p3-p1.json
```

`init` creates the workspace and refuses to overwrite one that exists. The workspace contains:

| File | What it is |
|---|---|
| `identity.json` | the agent id plus a random instance id |
| `secret.key` | the outcome-signing key, mode 0600 |
| `state.json` | state with a checksum and generation |
| `snapshots/` | copies taken before component changes |
| `components/` | the local components you registered |

If state is missing, corrupt, or belongs to another agent or instance, the runtime fails closed. Budgets in the composition are the owner's explicit limits: proposals per tick, pending proposals, evidence, work per tick, proposal lifetime and state size.

## 3. The host loop (JSON/JSONL, language-neutral)

| Step | Command | Notes |
|---|---|---|
| Give authorised evidence | `ingest FILE.jsonl` | `{"id", "kind": "evidence", "at", "sensitivity", "provenance", "body": {"type": ...}}`. Built-in body types: `relation`, `null_result`, `item`, `note`; your own use `x-<ns>/<name>@<n>`. Duplicates are skipped and conflicting ids rejected. Evidence is bounded. |
| Let it think | `tick --until N` | Idle ticks propose from what is already stored; no new event is needed. Each tick is one transaction. The runtime accounts work, errors and back-pressure even when nothing is proposed. |
| Read proposals | `proposals [--claim WORKER] [--max-sensitivity internal]` | Each proposal carries claim, test, reason code, provenance, the sensitivity derived from its evidence, and an expiry. Nothing is executed. |
| Report what happened | `sign FILE` then `submit FILE` | Each outcome is `{proposal_id, disposition: verified / rejected / inconclusive, useful, truth, resolves_item, evidence_ref, revision: 1}`. It is accepted only with an HMAC made from `secret.key`. Duplicates are no-ops, conflicts are refused, and outcomes after expiry are recorded as late and ignored. |
| Watch | `status` | last_ok, last_error, pending, last outcome, suppression counters, per-component status and the last tick's accounting. |

The trust boundary is the local process that can read `secret.key`. Only the host code that actually verified a result should sign it. There is no network authentication in this alpha.

Hosts:

- **Persistent VM:** `examples/hosts/agent-loop.sh` with the systemd unit `examples/hosts/noogenesis-agent.service`.
- **Ephemeral host:** run `tick --until N` when invoked.

See [examples/hosts/README.md](../examples/hosts/README.md).

## 4. Grow it

| What | Command |
|---|---|
| Check a composition | `python -m noogenesis.components check FILE` |
| Test a component | `python -m noogenesis.components conformance [--component-file F]` |
| Register your own component | `register-component examples/components/note_review.json` (copies the file and records its hash; a changed file fails closed) |
| Add / replace | `component add ID --ref name@version --config '{...}'`, `component replace ID --ref ...` |
| Disable / enable / retire | `component disable ID`, `component enable ID`, `component retire ID` |
| Undo a change | `snapshots`, then `rollback --to GEN` |
| Share the arrangement | `export-composition` (contains no evidence, proposals, outcomes or learned state) |

When you add or replace a component, it starts fresh and every other component keeps its state. Write a component against the protocol in [COMPONENTS.md](COMPONENTS.md). `examples/components/note_review.py` is a 40-line example.

A registered component is local code running with your privileges. Read it first. A manifest is a declaration, not a permission, and conformance is not a sandbox.

## 5. Report (optional)

If you share results, use [REPORTING.md](REPORTING.md):

- compare against your own baseline at a similar cost
- include failures, duplicates, downtime, false activations and operator interventions
- state what you kept, modified or removed

Share sanitized, generic lessons or tested components only. Never share private state, strategies or credentials. Nothing reports automatically.

## What the alpha is and is not

**What has been tested:** synthetic data only.

- two agents with different compositions
- real `SIGKILL` at the commit boundaries of tick and submit, followed by a rerun to the same state
- no cross-agent leakage, and HMAC-refused outcomes across agents
- custom component add, replace, disable and retire, with rollback
- restricted evidence tainting derived proposals
- queue limits, overruns and component exceptions contained

See `tests/test_agent.py`.

**Not shown yet:**

- operation on a real host
- network authentication
- concurrent writers across machines
- an in-process sandbox

Also note that the research parts included as built-ins mostly matched simple baselines (see `docs/results/`). Treat them as starting points to compare against, not as proven cognition.
