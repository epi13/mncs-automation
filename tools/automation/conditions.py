"""Condition evaluators: typed observations with tri-state results.

A condition answers with 0 (FALSE), 1 (TRUE), or 2 (UNKNOWN). UNKNOWN
covers backend errors, timeouts, and unreadable inputs -- it is a
first-class answer, never an exception, so the native edge logic can
treat it exactly once, in one place.

Kinds (bounded on purpose; no generic rules engine):
- test-verdict: run `mncs test` on a program; PASS -> TRUE, FAIL -> FALSE,
  anything else (infra, timeout, invalid) -> UNKNOWN with a note.
- path-changed: compare a file digest against the last observation;
  changed -> TRUE (and the new observation is returned for storage),
  same -> FALSE, unreadable -> UNKNOWN.
- resource-headroom: pass decoded Monitor fields and Forge observations
  to native Automation for admission and headroom evaluation. Missing or
  mismatched facts yield UNKNOWN.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import time
from typing import Any

from . import native
from .codes import COND_FALSE, COND_TRUE, COND_UNKNOWN


def _digest_file(path: Path) -> dict[str, Any]:
    data = path.read_bytes()
    return {"sha256": hashlib.sha256(data).hexdigest(),
            "size": len(data)}


def evaluate_test_verdict(*, mncs: str, program: str,
                          libraries: list[str] | None,
                          test_identities: list[str] | None,
                          timeout_s: int) -> tuple[int, dict[str, Any]]:
    try:
        result = native.run_test_suite(
            mncs=mncs, program=program, libraries=libraries,
            test_identities=test_identities, timeout_s=timeout_s)
    except native.NativeError as error:
        return COND_UNKNOWN, {"note": f"runner unreachable: {error}"}
    classification = result.get("classification")
    summary = result.get("summary") or {}
    evidence = {"classification": classification,
                "verdict": result.get("verdict"),
                "passed": summary.get("passed"),
                "failed": summary.get("failed"),
                "run_identity": (result.get("execution") or {}).get(
                    "run_identity")}
    label = (classification if isinstance(classification, str)
             and classification.isascii() and len(classification) <= 32 else "")
    args = [{"sequence": {"values": [{"byte": {"value": b}} for b in label.encode()]}}]
    condition = native.watch_condition(mncs, "test_verdict", args)
    if condition == COND_UNKNOWN:
        evidence["note"] = f"runner reported {classification}"
    return condition, evidence


def evaluate_path_changed(*, mncs: str, path: str, last_observed: dict[str, Any] | None,
                          allowed_roots: list[str]) -> tuple[int, dict[str, Any] | None]:
    """Return (cond, observation). Observation is None when unreadable."""
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = (Path.cwd() / candidate)
    resolved = candidate.resolve() if candidate.exists() else candidate
    roots = [Path(root).resolve() for root in allowed_roots] if allowed_roots else []
    if roots and not any(resolved == root or root in resolved.parents
                         for root in roots):
        return COND_UNKNOWN, None
    try:
        if not resolved.is_file():
            return COND_UNKNOWN, None
        observation = _digest_file(resolved)
        observation["path"] = str(resolved)
    except OSError:
        return COND_UNKNOWN, None
    same = observation["sha256"] == (last_observed or {}).get("sha256")
    args = [{"boolean": {"value": v}} for v in (last_observed is not None, same)]
    return native.watch_condition(mncs, "path_changed", args), observation


def evaluate_resource_headroom(
    *,
    mncs: str | None = None,
    path: str | None = None,
    document: dict[str, Any] | None = None,
    measurement_execution: str,
    measurement_subject_identity: str,
    intent_identity: str,
    requested_memory_bytes: int,
    measurement_scale_percent: int,
    minimum_host_headroom_bytes: int,
    max_age_ms: int,
    now_ms: int | None = None,
) -> tuple[int, dict[str, Any]]:
    """Decode Monitor/Forge observations for native admission and resource evaluation."""
    def unknown(reason: str) -> tuple[int, dict[str, Any]]:
        return COND_UNKNOWN, {
            "kind": "resource-headroom",
            "status": "unknown",
            "reason": reason,
            "intent_identity": intent_identity,
            "measurement_execution": measurement_execution,
            "measurement_subject_identity": measurement_subject_identity,
        }

    if document is None:
        if path is None:
            return unknown("monitor-projection-unavailable")
        try:
            source = Path(path)
            if not source.is_file():
                return unknown("monitor-projection-not-a-regular-file")
            with source.open("rb") as handle:
                raw = handle.read(4 * 1024 * 1024 + 1)
            if len(raw) > 4 * 1024 * 1024:
                return unknown("monitor-projection-exceeds-size-bound")
            document = json.loads(raw)
        except (OSError, ValueError) as error:
            return unknown(f"monitor-projection-unavailable:{str(error)[:160]}")
    if not isinstance(document, dict):
        return unknown("monitor-projection-malformed")

    def mapping(value):
        return value if isinstance(value, dict) else {}

    schema = document.get("schema")
    observed_at = document.get("observed_at")
    evaluated_at = now_ms if now_ms is not None else int(time.time() * 1000)
    host = mapping(document.get("host"))
    available = host.get("memory_available_bytes")
    records_document = mapping(document.get("execution_records"))
    records = records_document.get("records")
    match_count = 0
    measurement = {}
    if isinstance(records, list):
        for row in records:
            if isinstance(row, dict) and row.get("execution") == measurement_execution:
                match_count += 1
                measurement = row
    envelope = mapping(measurement.get("resource_envelope"))
    memory_limit = envelope.get("memory_max_bytes")
    peak = mapping(measurement.get("resource_observations")).get("cgroup_memory_peak_bytes")

    try:
        decision = native.evaluate_resource_headroom(
            mncs=native.find_mncs(mncs),
            snapshot=schema == "mncs.system-monitor.snapshot.v1",
            sample=schema == "mncs.system-monitor.resource-sample.v1",
            host_present=isinstance(document.get("host"), dict),
            observed=host.get("memory_available_status") == "observed",
            records_schema=records_document.get("schema") == "mncs.system-monitor.execution-records.v1",
            records_present=isinstance(records, list),
            matches=match_count,
            forge_receipt=measurement.get("source") == "forge_receipt",
            subject_matches=measurement.get("subject_identity") == measurement_subject_identity,
            declared=envelope.get("declared") is True,
            observed_at_ms=observed_at,
            now_ms=evaluated_at,
            max_age_ms=max_age_ms,
            host_available_bytes=available,
            envelope_memory_max_bytes=memory_limit,
            measured_peak_bytes=peak,
            requested_memory_bytes=requested_memory_bytes,
            scale_percent=measurement_scale_percent,
            minimum_host_headroom_bytes=minimum_host_headroom_bytes,
        )
    except native.NativeError as error:
        return unknown(f"automation-resource-decision-unavailable:{str(error)[:120]}")
    condition = decision.get("condition")
    reason_code = decision.get("reason")
    if (not isinstance(condition, int) or isinstance(condition, bool)
            or condition not in (COND_FALSE, COND_TRUE, COND_UNKNOWN)
            or not isinstance(reason_code, int) or isinstance(reason_code, bool)):
        return unknown("automation-resource-decision-malformed")
    admission_errors = {
        6: "unexpected-monitor-snapshot-schema",
        7: "monitor-observation-time-unavailable",
        8: "automation-evaluation-time-unavailable",
        9: "automation-resource-input-invalid:max_age_ms",
        10: "automation-resource-input-invalid:requested_memory_bytes",
        11: "automation-resource-input-invalid:measurement_scale_percent",
        12: "automation-resource-input-invalid:minimum_host_headroom_bytes",
        13: "host-memory-availability-not-observed",
        14: "host-memory-availability-unavailable",
        15: "forge-execution-records-unavailable",
        16: "forge-execution-records-malformed",
        17: "measurement-execution-missing-or-ambiguous",
        18: "measurement-is-not-a-forge-receipt",
        19: "measurement-subject-identity-mismatch",
        20: "forge-resource-envelope-unavailable",
        21: "forge-memory-envelope-unavailable",
        22: "forge-memory-measurement-unavailable",
    }
    if reason_code in admission_errors:
        return unknown(admission_errors[reason_code])
    reasons = {
        0: "resource-headroom-input-invalid",
        1: "monitor-observation-in-future",
        2: "monitor-observation-stale-or-in-future",
        3: "previous-measurement-exceeded-envelope",
        4: "current-host-headroom-insufficient",
        5: "resource-headroom-sufficient",
    }
    reason = reasons.get(reason_code, "automation-resource-reason-unknown")
    status = ("ready" if condition == COND_TRUE else
              "defer" if condition == COND_FALSE else "unknown")
    evidence = {
        "kind": "resource-headroom",
        "status": status,
        "reason": reason,
        "observed_at_ms": observed_at,
        "age_ms": decision["age_ms"],
        "measurement_execution": measurement_execution,
        "measurement_subject_identity": measurement_subject_identity,
        "measured_peak_bytes": peak,
        "measurement_envelope_bytes": memory_limit,
        "measurement_scale_percent": measurement_scale_percent,
        "scaled_measurement_bytes": decision["scaled_measurement_bytes"],
        "intent_identity": intent_identity,
        "compiler_estimate_bytes": requested_memory_bytes,
        "required_memory_bytes": decision["required_memory_bytes"],
        "total_required_memory_bytes": decision["total_required_memory_bytes"],
        "minimum_host_headroom_bytes": minimum_host_headroom_bytes,
        "host_available_bytes": available,
        "remaining_after_intent_bytes": decision["remaining_after_intent_bytes"],
        "remaining_after_reserve_bytes": decision["remaining_after_reserve_bytes"],
    }
    return condition, evidence


CONDITION_NAMES = {0: "false", 1: "true", 2: "unknown"}
