# mncs-automation

<!-- MNCS:generated:begin -->
## Project entry

mncs-automation owns persistent automation semantics (definitions, schedules, watches, occurrences, invocation intent); execution, planning, actions, events, telemetry, verdicts, and provenance stay with their owning subsystems.

Declared capabilities (declarations do not establish execution health):

- `automation-adoption/1` — native-adopt-decision (experimental)
- `automation-definition/1` — persistent-automation-definition (experimental)
- `automation-evaluation/1` — native-tick-decision (experimental)
- `automation-occurrence/1` — occurrence-and-invocation-record (experimental)
- `automation-reconciliation/1` — native-reconcile-decision (experimental)
- `automation-resource-headroom-evaluation/1` — read-only-resource-headroom-decision (experimental)
- `automation-revisit/1` — native-revisit-decision (experimental)
- `coherence-artifact-reconcile/1` — bounded-provider-artifact-reconcile (experimental)
- `coherence-routing/1` — native-affected-pass-decision (experimental)

Semantic sources and ownership: `.mncs/projections.json`.
<!-- MNCS:generated:end -->

Persistent, typed, explainable automation for MNCS. Automation decides
**when** declared work becomes eligible; Forge, Test, and Doctor decide
how it executes. There is one canonical implementation.

## Quick start

```text
python3 tools/mncs_automation.py define --file my-def.json
python3 tools/mncs_automation.py tick --dry-run --now-ms 1780318740000
python3 tools/mncs_automation.py tick
python3 tools/mncs_automation.py why my-automation
python3 tools/mncs_automation.py run --passes 10   # daemon (bounded here)
```

Definitions are structured JSON (`mncs.automation-definition/1`), not
cron strings. See [`docs/MODEL.md`](docs/MODEL.md). Ownership and
boundaries: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md). Known gaps:
[`docs/PRESSURES.md`](docs/PRESSURES.md).

## Layout

- `native/mncs/automation/` — `time`, `schedule`, `trigger`,
  `evaluation`, `reconcile`, `projection`, `revisit`, `coherence`,
  `provider`, `json_codec`, and `model` semantics (73 embedded native tests
  plus 11 convergence tests in `tests/native/automation_convergence_tests.mncs`).
- `apps/` and `programs/` — Gen-10 native MNCS applications
  (`mncs-automation.json`, `mncs-automation-reconcile.json`,
  `mncs-automation-coherence.json`, `mncs-automation-resource.json`) with
  real `fs_durable` persistence, `clock_read()`, SHA-256 `auto-<8hex>`
  identity, and `std.process` target dispatch.
- `tools/automation/`, `tools/mncs_automation.py`, `tools/reconcile.py`,
  `tools/coherence_provider.py` — controlled-retention host transport
  (cross-process `flock`, IANA `tzdata`, >1024-byte I/O, timed daemon sleep,
  and `mncs-forge` `ProviderArtifact` bridge; tracked in
  `native-userland-status.json` and `docs/LANGUAGE_PRESSURES.md`).
- `tests/test_automation.py`, `tests/test_reconcile.py`,
  `tests/test_coherence.py`, `tests/native/automation_convergence_tests.mncs`
  — native and deterministic host verification suites.
- `tests/fixtures/` — tiny typed-call and condition programs.
- `docs/rfcs/0001-foundation.md` — original intent (historical; the
  architecture docs are authoritative).

## Verification

```text
export MNCS_BIN=../mncs-language/target/debug/mncs
export MNCS_LANGUAGE_ROOT=../mncs-language
export MNCS_TEST_NATIVE=../mncs-test/native
python3 -m unittest tests.test_automation
```

Native suites also run standalone, e.g.
`mncs test native/mncs/automation/evaluation.mncs --library ...`.
