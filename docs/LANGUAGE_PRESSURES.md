# MNCS language pressure ledger

Record workload, observed behavior, required semantic, reproducer, owner, workaround and closure verification.

## Initial pressure targets

- typed effect/capability declarations
- concise workflow/graph syntax
- closures and values crossing durable step boundaries
- serializable workflow state and type/schema evolution
- async structured concurrency and cancellation
- typed retries/timeouts/idempotency metadata
- schedule/time primitives
- event identity, deduplication and replay
- plugin/adapter interfaces
- opaque credential/secret handle types
- reflection/introspection for graph visualization and evidence
- diagnostics that identify the exact workflow step and effect boundary

A workaround that makes an automation run is not enough to close a pressure item if its effects cannot be inspected or safely replayed.

## Gen-10 Native Convergence Pressures (2026-12-27)

### AUTO-LP1: No cross-process file locking (`flock` / `O_CREAT|O_EXCL`) in `fs_durable`

- **Workload**: `mncs-automation` single-node mutual exclusion across concurrent `tick` / `recover` / `run` processes (`tools/automation/store.py::locked`).
- **Observed behavior**: `mncs.platform.fs_durable.v1` provides `fs_create_file`, `fs_append_bytes_at`, `fs_sync_at`, `fs_rename_at`, and `fs_delete_at` over `--grant-fs`, but exposes no advisory lock (`flock`/`fcntl`) or exclusive-create (`O_EXCL`) primitive. Two concurrent native `mncs-gen10 run-app apps/mncs-automation.json -- tick` processes racing on the same `fs_root` cannot serialize `evaluate_tick` + `pending` + target dispatch natively.
- **Required semantic**: Scoped, capability-authorized mutual-exclusion lock (`fs_lock_acquire` / `fs_lock_release` or lease-backed lock) over `fs_root` with automatic release on process exit/crash.
- **Owner**: `mncs-platform` / `mncs-language` runtime (`fs_durable` effects).
- **Reproducer**: Invoke two concurrent `mncs-gen10 run-app apps/mncs-automation.json -- tick` processes against one due one-shot definition in a shared `fs_root`.
- **Controlled retention**: `tools/automation/store.py` (`fcntl.flock`) is retained until native cross-process locking lands.
- **Closure verification**: Two concurrent native `tick` processes racing on one due occurrence must produce at most 1 entry in an independent external target invocation ledger.

### AUTO-LP2: No IANA timezone database (`tzdata`) or DST resolution in `mncs-stdlib`

- **Workload**: `daily-local` schedules with IANA timezone names (e.g., `America/New_York`, `Asia/Kolkata`, `Australia/Lord_Howe`) and explicit DST policies (spring-forward gap shifts forward; fall-back fold selects first occurrence).
- **Observed behavior**: `mncs.std.clock.v1` provides UTC-only calendar math (`utc_date`, `valid_date`) and `clock_read()` returns UTC epoch millis. Native `mncs.automation.schedule.v1` explicitly defers `DailyLocal` (kind 3), and `mncs.automation.model.v1` rejects `daily-local` rather than silently substituting fixed offsets or UTC.
- **Required semantic**: Read-only IANA tzdb resolution (`tz_resolve(zone, local_date, hour, minute) -> (utc_ms, fold/gap classification)`).
- **Owner**: `mncs-stdlib` / `mncs-platform`.
- **Reproducer**: Submit a `daily-local` definition with `"tz": "America/New_York"` to `apps/mncs-automation.json -- validate`; rejected fail-closed with exit code 1.
- **Controlled retention**: `tools/automation/tzbridge.py` (`zoneinfo.ZoneInfo`) is retained for `daily-local` schedules.
- **Closure verification**: Native `daily-local` matches `tzbridge.resolve_wall_time` across spring-forward gaps, fall-back folds, non-whole-hour offsets (`Asia/Kolkata` +05:30, `Australia/Lord_Howe` +10:30/+11:00), and rejects invalid zone names.

### AUTO-LP3: 1024-byte `ApplicationContext.stdin` / `ApplicationExit.stdout`, 64-byte `fs_create_file` chunks, and flat `fs_root` directory

- **Workload**: Reading arbitrary System Monitor JSON snapshots (up to 4 MiB), listing up to 256 automations, streaming long `occurrences/<aid>.jsonl` histories, and reading/writing nested state directories (`definitions/`, `state/`, `occurrences/`, `artifacts/`).
- **Observed behavior**: `mncs.std.application.v1` bounds `stdin` and `stdout` to `[byte; up_to 1024]`. `fs_create_file` / `fs_read_bytes_at` / `fs_append_bytes_at` operate on `[byte; up_to 64]` chunks inside a single flat directory with no `mkdir` or subdirectory navigation.
- **Required semantic**: Multi-page / streaming stdin/stdout in `mncs.std.application`, larger chunk/page writes, and scoped subdirectory navigation in `mncs.platform.fs_durable`.
- **Owner**: `mncs-stdlib` (`std.application`), `mncs-platform` (`fs_durable`), `mncs-language` runtime.
- **Reproducer**: Pass a >1024-byte System Monitor JSON snapshot to `apps/mncs-automation-resource.json` or list >12 automations via `apps/mncs-automation.json -- list`.
- **Workaround / retention**: Native CLI uses flat prefixed filenames (`def_<aid>.json`, `state_<aid>.json`, `occ_<aid>.jsonl`) with 64-byte chunked atomic writes; `tools/automation/` is retained for nested-directory compatibility and >1024-byte I/O.
- **Closure verification**: Native CLI reads/writes nested `definitions/`/`state/`/`occurrences/` layouts and processes 4 MiB System Monitor snapshots without truncation.

### AUTO-LP4: No bounded `sleep_ms` / timer wait effect for daemon idle loops

- **Workload**: `mncs-automation run --max-idle-s S --passes N` sleeping until `min(next_wakeup - now, max_idle_s)` between passes.
- **Observed behavior**: `clock_read()` reads current epoch millis, but MNCS-Lang exposes no `sleep_ms(duration)` effect. Native `apps/mncs-automation.json -- run <passes>` executes `N` real sequential passes, but cannot sleep between passes without busy-waiting or a host driver.
- **Required semantic**: Bounded capability-authorized `clock_sleep_ms(duration_ms)` effect.
- **Owner**: `mncs-language` runtime / `mncs-platform`.
- **Controlled retention**: `tools/automation/engine.py::run_loop` (`time.sleep`) is retained for timed idle waits.

### AUTO-LP5: Dynamic multi-executable target dispatch and `O_NOFOLLOW`/`fstat` TOCTOU verification

- **Workload**: Single `tick` pass dispatching heterogeneous targets (`mncs-test`, `mncs-call`, `mncs-doctor`, `mncs-env`), and `provider_inputs.py` verifying `MNCS_ENV_INPUT_ARTIFACT_DIR` with `O_NOFOLLOW` + pre/post-read `(dev, ino, size, mtime, ctime)` checks.
- **Observed behavior**: `mncs.std.process.v1` binds one executable per named capability; `fs_durable` refuses symlinks (`kind == 2`) but does not expose inode/mtime identity or multi-root dynamic grants.
- **Owner**: `mncs-platform` / `mncs-environment`.
- **Controlled retention**: `tools/automation/targets.py` and `tools/automation/provider_inputs.py` are retained for heterogeneous target dispatch and Environment bwrap provider-input verification.

### AUTO-LP6: Retained `mncs-forge` Python `ProviderArtifact` plugin boundary (`tools/coherence_provider.py`)

- **Workload**: `coherence-artifact-reconcile/1` consumed by `mncs-forge` via `from mncs_forge.provider_artifacts import ProviderArtifact` (`libmncs_embed.so`).
- **Observed behavior**: `tools/coherence_provider.py` is imported as a Python module by `mncs-forge`. Retiring it before `mncs-forge` migrates to pure Gen-10 native application descriptors would break downstream `mncs-forge` / `mncs-environment` callers.
- **Owner**: `mncs-forge` (provider-artifact loader migration).
- **Controlled retention**: `tools/coherence_provider.py` and `.mncs/coherence-artifact.json` are retained alongside the new pure-native `apps/mncs-automation-coherence.json`.
