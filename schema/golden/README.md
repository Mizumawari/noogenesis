# Golden schema fixtures

Shared by the Python package (`tests/test_events.py`) and the Go kit (`devices/go/device`). Every implementation of the event schema must:

- accept every line of `valid.jsonl` (unknown fields are ignored; omitted `magnitude`, `confidence` and `schema` default to 1, `sensitivity` to `public`);
- reject every line of `invalid.jsonl`.

Rejected cases: missing or empty `id`, `source`, `observed_at`, `type` or `entity`; confidence outside [0, 1]; negative magnitude; unknown schema version; unknown sensitivity; non-positive TTL; non-finite numbers (`1e999`); numbers given as strings or booleans; `tags` that is not a list of strings; a line that is not a JSON object.

Add a case here before changing parsing in either language.
