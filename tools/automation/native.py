"""Compiler bridge: `mncs call`, inventories, and the typed-value wire.

All MNCS semantics flow through this module. The host never re-derives a
schedule, edge, or firing decision -- it encodes arguments, invokes the
native function, and decodes the returned record. A subprocess that fails
to return a decision is an evaluation error, never a fabricated decision.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
NATIVE_DIR = REPO_ROOT / "native"


def cache_dir(explicit: str | None = None) -> str:
    """Shared compiler cache (content-keyed by the compiler itself)."""
    if explicit:
        return explicit
    env = os.environ.get("MNCS_CACHE_DIR")
    if env:
        return env
    provider_cache = os.environ.get("MNCS_PROVIDER_CACHE")
    if provider_cache:
        return provider_cache
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(
        os.path.expanduser("~"), ".cache")
    return os.path.join(base, "mncs-automation")


def find_mncs(explicit: str | None = None) -> str:
    if explicit:
        return explicit
    env = os.environ.get("MNCS_BIN") or os.environ.get("MNCS_BINARY")
    if env:
        return env
    root = os.environ.get("MNCS_LANGUAGE_ROOT")
    language_root = (Path(root) if root else
                     REPO_ROOT.parent / "mncs-language")
    for profile in ("release", "debug"):
        candidate = language_root / "target" / profile / "mncs"
        if candidate.is_file():
            return str(candidate)
    return "mncs"


def default_libraries(extra: list[str] | None = None) -> list[str]:
    libraries: list[str] = []
    test_native = os.environ.get("MNCS_TEST_NATIVE")
    test_native_root = (Path(test_native) if test_native else
                        REPO_ROOT.parent / "mncs-test" / "native")
    if test_native_root.is_dir():
        libraries.append(str(test_native_root))
    language_root = os.environ.get("MNCS_LANGUAGE_ROOT")
    language_library = (Path(language_root) / "library" if language_root else
                        REPO_ROOT.parent / "mncs-language" / "library")
    if language_library.is_dir():
        libraries.append(str(language_library))
    for item in extra or []:
        if item not in libraries:
            libraries.append(item)
    return libraries


class NativeError(RuntimeError):
    pass


def _run(command: list[str], timeout_s: int, **kwargs: Any) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(command, capture_output=True, text=True,
                              timeout=timeout_s, **kwargs)
    except (OSError, subprocess.SubprocessError) as error:
        raise NativeError(f"cannot start compiler: {error}")


def call_function(*, mncs: str, program: str, module: str, function: str,
                  args: list[dict[str, Any]], libraries: list[str] | None = None,
                  grants: dict[str, Any] | None = None,
                  timeout_s: int = 120,
                  cache: str | None = None) -> dict[str, Any]:
    """Invoke a native function; return the decoded `call` document."""
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
                                     encoding="utf-8") as handle:
        json.dump(args, handle)
        args_path = handle.name
    command = [mncs, "call", program, "--module", module,
               "--function", function, "--args", args_path,
               "--cache-dir", cache or cache_dir()]
    for library in default_libraries(libraries):
        command += ["--library", library]
    grants = grants or {}
    for capability in grants.get("process", []):
        command += ["--grant-process", capability]
    if grants.get("structured"):
        command += ["--grant-structured", "capability=default"]
    for root in grants.get("fs", []):
        command += ["--grant-fs", root]
    try:
        completed = _run(command, timeout_s)
    finally:
        try:
            os.unlink(args_path)
        except OSError:
            pass
    try:
        document = json.loads(completed.stdout)
    except ValueError:
        raise NativeError(f"compiler returned non-JSON: "
                          f"{completed.stderr.strip()[:400]}")
    return document


def decode_record(returned: list[dict[str, Any]]) -> dict[str, Any]:
    """Decode the first returned value into plain JSON scalars."""
    if not returned:
        raise NativeError("compiler returned no values")
    return _plain(returned[0])


def _plain(value: dict[str, Any]) -> Any:
    if not isinstance(value, dict) or len(value) != 1:
        raise NativeError(f"unexpected wire value {value!r}")
    tag, body = next(iter(value.items()))
    if tag == "integer":
        return body["value"]
    if tag == "boolean":
        return body["value"]
    if tag == "finite":
        return {"variant": body.get("variant_identity", body.get("variant")),
                "type": body.get("type_identity", body.get("type")),
                "discriminant": body.get("discriminant")}
    if tag == "record":
        fields = body["fields"]
        if isinstance(fields, dict):
            return {name: _plain(item) for name, item in fields.items()}
        return {name: _plain(item) for name, item in fields}
    if tag == "sequence":
        return [_plain(item) for item in body["values"]]
    raise NativeError(f"unknown wire tag {tag!r}")


def declaration_inventory(*, mncs: str, program: str,
                          libraries: list[str] | None = None,
                          timeout_s: int = 120) -> dict[str, Any]:
    command = [mncs, "declaration-inventory", program]
    completed = _run(command, timeout_s)
    try:
        return json.loads(completed.stdout)
    except ValueError:
        raise NativeError(f"inventory returned non-JSON for {program}")


def run_test_suite(*, mncs: str, program: str,
                   libraries: list[str] | None = None,
                   test_identities: list[str] | None = None,
                   result_path: str | None = None,
                   timeout_s: int = 300) -> dict[str, Any]:
    command = [mncs, "test", program]
    for library in default_libraries(libraries):
        command += ["--library", library]
    for identity in test_identities or []:
        command += ["--test-identity", identity]
    if result_path:
        command += ["--result", result_path]
    completed = _run(command, timeout_s)
    try:
        return json.loads(completed.stdout)
    except ValueError:
        raise NativeError(f"test runner returned non-JSON for {program}: "
                          f"{completed.stderr.strip()[:400]}")


def watch_condition(mncs: str, function: str, args: list[dict[str, Any]]) -> int:
    document = call_function(
        mncs=mncs, program=str(NATIVE_DIR / "mncs/automation/watch.mncs"),
        module="mncs.automation.watch.v1", function=function, args=args)
    try:
        value = document["call"]["returned"][0]["integer"]["value"]
    except (KeyError, IndexError, TypeError) as error:
        raise NativeError("missing watch decision") from error
    if document.get("status") != "returned" or type(value) is not int or value not in (0, 1, 2):
        raise NativeError("invalid watch decision")
    return value


def evaluate_tick(*, mncs: str, schedule_fields: bool = False, libraries: list[str] | None = None,
                  timeout_s: int = 60, **fields: Any) -> dict[str, Any]:
    """Call native `evaluate_tick`; return the decoded TickDecision."""
    order = ("sched_kind", "p1", "p2", "trig_kind", "edge", "prev_cond",
             "cond", "prev_seq", "last_at_ms", "now_ms", "misfire", "bound",
             "first")
    function = "evaluate_tick"
    if "cadence_ms" in fields:
        function = "evaluate_watch"
        order = ("edge", "prev_cond", "cond", "prev_seq", "now_ms", "cadence_ms")
    elif schedule_fields:
        function = "evaluate_definition"
        order = ("sched_kind", "p1", "p2", "prev_seq", "last_at_ms", "now_ms",
                 "misfire", "bound", "evaluated")
    args = [{"integer": {"value": int(fields[name])}} for name in order]
    document = call_function(
        mncs=mncs,
        program=str(NATIVE_DIR / "mncs" / "automation" / "evaluation.mncs"),
        module="mncs.automation.evaluation.v1",
        function=function,
        args=args,
        libraries=default_libraries((libraries or []) + [str(NATIVE_DIR)]),
        timeout_s=timeout_s,
    )
    if document.get("status") != "returned":
        raise NativeError(f"native evaluation failed: "
                          f"{document.get('error', document) }")
    decision = decode_record(document["call"]["returned"])
    if function == "evaluate_definition":
        if (not isinstance(decision.get("tick"), dict)
                or not isinstance(decision.get("completes"), bool)):
            raise NativeError("invalid schedule evaluation")
        decision = {**decision["tick"], "completes": decision["completes"]}
    if function == "evaluate_watch":
        try:
            watch = decision
            decision = watch["tick"]
            decision["wakeup_ms"] = watch["wide_ms"] or watch["deadline_ms"]
        except (KeyError, TypeError) as error:
            raise NativeError("invalid watch evaluation") from error
    for key in ("fire", "seq", "at_ms", "wakeup_ms", "reason",
                "missed_from", "missed_to", "new_prev"):
        if key not in decision:
            raise NativeError(f"native decision missing {key}")
    return decision


def evaluate_resource_headroom(*, mncs: str,
                               libraries: list[str] | None = None,
                               timeout_s: int = 60,
                               **fields: Any) -> dict[str, Any]:
    """Call Automation's native resource-headroom predicate."""
    order = (
        "observed_at_ms", "now_ms", "max_age_ms",
        "host_available_bytes", "envelope_memory_max_bytes",
        "measured_peak_bytes", "requested_memory_bytes",
        "scale_percent", "minimum_host_headroom_bytes",
    )
    # Invalid and missing quantities share a sentinel outside the nonnegative domain.
    def number(value):
        return value if type(value) is int and 0 <= value < 2**63 else -1

    args = [{"integer": {"value": number(fields[name])}} for name in order]
    for name in ("snapshot", "sample", "host_present", "observed", "records_schema",
                 "records_present", "matches", "forge_receipt", "subject_matches", "declared"):
        kind = "integer" if name == "matches" else "boolean"
        args.append({kind: {"value": fields[name]}})
    document = call_function(
        mncs=mncs,
        program=str(NATIVE_DIR / "mncs" / "automation" / "evaluation.mncs"),
        module="mncs.automation.evaluation.v1",
        function="evaluate_monitor_sample",
        args=args,
        libraries=default_libraries((libraries or []) + [str(NATIVE_DIR)]),
        timeout_s=timeout_s,
    )
    if document.get("status") != "returned":
        raise NativeError(f"native resource evaluation failed: "
                          f"{document.get('error', document)}")
    decision = decode_record(document["call"]["returned"])
    for key in ("condition", "reason", "age_ms", "scaled_measurement_bytes",
                "required_memory_bytes", "total_required_memory_bytes",
                "remaining_after_intent_bytes", "remaining_after_reserve_bytes"):
        if key not in decision:
            raise NativeError(f"native resource decision missing {key}")
    return decision


RECONCILE_PROGRAM = str(NATIVE_DIR / "mncs" / "automation" / "reconcile.mncs")
RECONCILE_MODULE = "mncs.automation.reconcile.v1"


def reconcile_tick(*, mncs: str, libraries: list[str] | None = None,
                   timeout_s: int = 60, **fields: Any) -> dict[str, Any]:
    """Call native `reconcile_tick`; return the decoded ReconcileDecision."""
    order = ("canonical_gen", "observed_gen", "verdict", "require_verified",
             "unpublished", "threshold", "oldest_unpublished_ms", "now_ms",
             "max_latency_ms")
    args = [{"integer": {"value": int(fields[name])}} for name in order]
    document = call_function(
        mncs=mncs,
        program=RECONCILE_PROGRAM,
        module=RECONCILE_MODULE,
        function="reconcile_tick",
        args=args,
        libraries=default_libraries((libraries or []) + [str(NATIVE_DIR)]),
        timeout_s=timeout_s,
    )
    if document.get("status") != "returned":
        raise NativeError(f"native reconcile failed: "
                          f"{document.get('error', document)}")
    decision = decode_record(document["call"]["returned"])
    for key in ("action", "reason", "new_observed", "publish",
                "publish_reason", "wakeup_ms"):
        if key not in decision:
            raise NativeError(f"native reconcile decision missing {key}")
    return decision


PROJECTION_PROGRAM = str(NATIVE_DIR / "mncs" / "automation" / "projection.mncs")
PROJECTION_MODULE = "mncs.automation.projection.v1"


def plan_tick(*, mncs: str, libraries: list[str] | None = None,
              timeout_s: int = 60, **fields: Any) -> dict[str, Any]:
    """Call native `plan_tick`; return the decoded ProjectionPlan."""
    order = ("canonical_gen", "observed_gen", "inputs_changed", "verdict",
             "require_verified", "repo", "branch", "claim", "target",
             "region", "output", "splice_ok", "defer_count", "defer_bound",
             "unpublished", "threshold", "oldest_unpublished_ms", "now_ms",
             "max_latency_ms")
    args = [{"integer": {"value": int(fields[name])}} for name in order]
    document = call_function(
        mncs=mncs,
        program=PROJECTION_PROGRAM,
        module=PROJECTION_MODULE,
        function="plan_tick",
        args=args,
        libraries=default_libraries((libraries or []) + [str(NATIVE_DIR)]),
        timeout_s=timeout_s,
    )
    if document.get("status") != "returned":
        raise NativeError(f"native plan failed: "
                          f"{document.get('error', document)}")
    plan = decode_record(document["call"]["returned"])
    artifact = document["call"].get("artifact_sha256")
    if (not isinstance(artifact, str) or len(artifact) != 64
            or any(c not in "0123456789abcdef" for c in artifact)):
        raise NativeError("native plan missing valid artifact digest")
    plan["artifact_sha256"] = artifact
    for key in ("gate", "gate_reason", "action", "reason", "new_canonical",
                "new_observed", "publish", "publish_reason", "wakeup_ms",
                "execute"):
        if key not in plan:
            raise NativeError(f"native plan missing {key}")
    return plan


def adopt_observed(*, mncs: str, libraries: list[str] | None = None,
                   timeout_s: int = 60, observed_gen: int,
                   regenerated_gen: int,
                   canonical_gen: int) -> dict[str, Any]:
    """Call native `adopt_observed`; return the decoded AdoptDecision."""
    args = [{"integer": {"value": int(value)}} for value in
            (observed_gen, regenerated_gen, canonical_gen)]
    document = call_function(
        mncs=mncs,
        program=RECONCILE_PROGRAM,
        module=RECONCILE_MODULE,
        function="adopt_observed",
        args=args,
        libraries=default_libraries((libraries or []) + [str(NATIVE_DIR)]),
        timeout_s=timeout_s,
    )
    if document.get("status") != "returned":
        raise NativeError(f"native adopt failed: "
                          f"{document.get('error', document)}")
    decision = decode_record(document["call"]["returned"])
    for key in ("accept", "new_observed", "reason"):
        if key not in decision:
            raise NativeError(f"native adopt decision missing {key}")
    return decision


def revisit_tick(*, mncs: str, libraries: list[str] | None = None,
                 timeout_s: int = 60, wait: int, event: int) -> bool:
    """Call native `revisit_tick`; return whether to reconsider."""
    args = [{"integer": {"value": int(wait)}},
            {"integer": {"value": int(event)}}]
    document = call_function(
        mncs=mncs,
        program=PROJECTION_PROGRAM,
        module=PROJECTION_MODULE,
        function="revisit_tick",
        args=args,
        libraries=default_libraries((libraries or []) + [str(NATIVE_DIR)]),
        timeout_s=timeout_s,
    )
    if document.get("status") != "returned":
        raise NativeError(f"native revisit failed: "
                          f"{document.get('error', document)}")
    decision = decode_record(document["call"]["returned"])
    if not isinstance(decision, bool):
        raise NativeError(f"native revisit returned non-bool {decision!r}")
    return decision
