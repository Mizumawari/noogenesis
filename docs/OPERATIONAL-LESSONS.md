# Operational & Testing Lessons

Practical engineering lessons gathered from offline synthetic experiments and shadow-mode VPS resident deployments of Noogenesis.

## 1. Testing Against Real Production Schemas
- **Drive fixtures through `Runtime.ingest()`**: Never populate `st["evidence"]` with hand-crafted flat dicts in regression tests. `ingest()` wraps each record as `{"record": rec, "sha": sha, "seq": ...}`; bypassing `ingest()` in tests can mask real bugs such as `compact()` failing to traverse `entry["record"]["provenance"]` transitively.
- **Run VPS resident tests in CI**: Include `deployment/vps/test_*.py` alongside `tests/` in CI so probe freshness, clock-skew, and malformed-JSON guards are verified on every pull request.

## 2. Component Loading & Containment
- **Validate before execution**: In `Registry.register_file()`, validate the component manifest and check duplicate `ref` **before** calling `spec.loader.exec_module()`.
- **Resolve symlinks with `os.path.realpath()`**: Checking `os.path.abspath()` alone does not prevent a symlink inside the component directory from loading a Python module outside it.
- **Contain malformed component telemetry**: Both generators and selectors must sanitize `last_work()` (`work if type(work) is int else 0`) so a misbehaving component cannot break atomic state commits, while preserving per-component overrun isolation so one broken generator does not suppress healthy generators.

## 3. Restart-First Resident Efficiency
- **Append-level outbox locking**: Hold outbox locks per append rather than across an entire resident loop so transient contention cannot stall the resident process.
- **Bounded work & delta-first autonomous sessions**: Follow `AGENTS.md`'s bounded-task protocol—check stop switches, remaining budget, and deltas since the last generation/commit; stop early when no evidence-producing task is ready rather than spending quota on redundant reports.
- **Public-boundary hygiene**: Keep private host names, internal repository names, and verbatim operator chat logs out of public documentation and test fixtures; publish only generic role descriptions and reproducible synthetic results.
