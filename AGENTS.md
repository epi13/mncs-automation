# Agent and contributor contract

- Prefer `mncs-language` for workflow/runtime implementation.
- Automation semantics live in `native/mncs/automation/`, and Gen-10 native
  applications live in `apps/` + `programs/` (`apps/mncs-automation.json`,
  `apps/mncs-automation-reconcile.json`, `apps/mncs-automation-coherence.json`,
  `apps/mncs-automation-resource.json`). The retained Python host layer
  (`tools/automation/`, `tools/mncs_automation.py`, `tools/reconcile.py`,
  `tools/coherence_provider.py`) is transport only (cross-process `flock`,
  IANA `tzdata`, >1024-byte I/O, timed sleep, and Forge `ProviderArtifact`
  integration — see `native-userland-status.json` and `docs/LANGUAGE_PRESSURES.md`).
  Never re-derive a schedule, edge, or firing decision in host code — call
  native `evaluate_tick` and persist what it returns.
- Time is always injectable: production reads the wall clock once per
  pass; tests pass `--now-ms`. No `now()` calls inside decision paths.
- Permissions/capabilities are explicit; credentials remain opaque and least-privilege.
- Retry and resume behavior must account for idempotency and partial completion.
- Do not hide side effects, background tasks or durable state transitions.
- Record language/compiler/runtime pressure in `docs/LANGUAGE_PRESSURES.md`;
  automation-workload gaps go in `docs/PRESSURES.md`.
- Tests should cover replay, duplicate events, failures, retries, time and schema evolution.
- `mncs-language` and `mncs-compiler` are read-only; reach them via the
  `mncs` binary only. Repositories on active campaign branches are
  read-only: inspect, never modify.
- Occurrence identities fire at most once, including across crashes.
  Never invent random IDs where deterministic identity works.
- Unknown fields in definitions are rejected; unknown conditions never
  fire and never count as false.
