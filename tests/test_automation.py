"""Host test suite for the canonical Automation system.

Time is injected everywhere (`tick(..., now_ms=...)`); no test sleeps
for real time. Native semantics execute for real through `mncs call`
and `mncs test` (skipped cleanly when the compiler binary is absent);
orchestration, persistence, and policy are asserted against the state
directory, never against wall-clock behavior.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import random
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
import sys

sys.path.insert(0, str(REPO / "tools"))

from automation import (cli, codes, engine, model, native, provider_inputs,
                       store, targets)  # noqa: E402
from automation.model import DefinitionError  # noqa: E402

FIXTURES = REPO / "tests" / "fixtures"
WORKSPACE = Path(os.environ.get("MNCS_WORKSPACE_ROOT", str(REPO.parent)))


class EnvironmentProviderInputTests(unittest.TestCase):
    def test_manifest_declares_resource_evaluation_without_scheduler_writes(self) -> None:
        manifest = json.loads((REPO / ".mncs" / "project.json").read_text())
        contract = next(
            item for item in manifest["contracts"]["provides"]
            if item["contract"] == "automation-resource-headroom-evaluation"
        )
        self.assertEqual(contract["effects"], ["read"])
        self.assertEqual(contract["invocation"]["kind"], "python")
        self.assertEqual(contract["invocation"]["path"], "tools/mncs_automation.py")
        self.assertEqual(
            contract["invocation"]["fixed_argv"], ["resource-evaluate"]
        )

    def _arguments(self) -> list[str]:
        return [
            "resource-evaluate",
            "--input-name", "monitor-sample",
            "--measurement-execution", "forge-execution-next",
            "--measurement-subject-identity", "a" * 64,
            "--intent-identity", "compiler-intent-next",
            "--requested-memory-bytes", "2048",
            "--measurement-scale-percent", "125",
            "--minimum-host-headroom-bytes", "256",
            "--max-age-ms", "60000",
            "--now-ms", "15000",
        ]

    def _environment(self, root: Path, content: bytes, *, digest: str | None = None) -> dict[str, str]:
        input_root = root / "input"
        output_root = root / "output"
        input_root.mkdir()
        output_root.mkdir()
        local_path = input_root / "0000.artifact"
        local_path.write_bytes(content)
        local_path.chmod(0o400)
        artifact = {
            "name": "monitor-sample",
            "capability": "mncs-system-monitor:system-resource-sample",
            "binding_id": "cap_0123456789abcdef",
            "store_reference": "mncs-store:ses_fixture:capability-invocation-artifacts:" + "b" * 64,
            "path": "system-resource-sample.json",
            "byte_count": len(content),
            "sha256": digest or hashlib.sha256(content).hexdigest(),
            "local_path": "0000.artifact",
        }
        other_content = b'{"unselected":true}'
        other_path = input_root / "0001.artifact"
        other_path.write_bytes(other_content)
        other_path.chmod(0o400)
        other_artifact = {
            **artifact,
            "name": "unselected-input",
            "path": "unselected.json",
            "byte_count": len(other_content),
            "sha256": hashlib.sha256(other_content).hexdigest(),
            "local_path": "0001.artifact",
        }
        manifest = {
            "schema_version": provider_inputs.INPUT_SCHEMA,
            "session_id": "ses_fixture",
            "artifacts": [artifact, other_artifact],
        }
        return {
            "MNCS_ENV_INPUT_ARTIFACT_DIR": str(input_root),
            "MNCS_ENV_INPUT_ARTIFACTS_JSON": json.dumps(manifest),
            "MNCS_ENV_SESSION_ARTIFACT_DIR": str(output_root),
        }

    def test_resource_evaluate_consumes_and_retains_environment_input(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            sample = {
                "schema": "mncs.system-monitor.resource-sample.v1",
                "observed_at": 10_000,
                "host": {
                    "memory_available_status": "observed",
                    "memory_available_bytes": 8_192,
                },
                "execution_records": {
                    "schema": "mncs.system-monitor.execution-records.v1",
                    "records": [{
                        "execution": "forge-execution-next",
                        "source": "forge_receipt",
                        "subject_record_id": "compiler-task-next",
                        "subject_identity": "a" * 64,
                        "resource_envelope": {
                            "declared": True,
                            "memory_max_bytes": 4_096,
                        },
                        "resource_observations": {
                            "cgroup_memory_peak_bytes": 3_000,
                        },
                    }],
                },
            }
            content = json.dumps(sample).encode("utf-8")
            environment = self._environment(root, content)
            native_decision = {
                "condition": codes.COND_TRUE,
                "reason": 5,
                "age_ms": 5_000,
                "scaled_measurement_bytes": 3_750,
                "required_memory_bytes": 2_048,
                "total_required_memory_bytes": 6_095,
                "remaining_after_intent_bytes": 6_144,
                "remaining_after_reserve_bytes": 5_888,
            }
            output = io.StringIO()
            with (patch.dict(os.environ, environment),
                  patch.object(cli.conditions.native, "find_mncs",
                               return_value="stub-mncs"),
                  patch.object(cli.conditions.native, "evaluate_resource_headroom",
                               return_value=native_decision) as evaluate,
                  redirect_stdout(output)):
                result_code = cli.main(self._arguments())

            self.assertEqual(result_code, 0)
            result = json.loads(output.getvalue())
            self.assertEqual(result["condition"], "true")
            self.assertEqual(result["evidence"]["status"], "ready")
            self.assertEqual(result["evidence"]["measurement_execution"],
                             "forge-execution-next")
            self.assertEqual(result["evidence"]["measured_peak_bytes"], 3_000)
            self.assertEqual(result["input_artifact"]["name"], "monitor-sample")
            self.assertEqual(
                result["input_artifact"]["sha256"], hashlib.sha256(content).hexdigest()
            )
            self.assertEqual(result["input_artifact"]["byte_count"], len(content))
            self.assertEqual(evaluate.call_args.kwargs["mncs"], "stub-mncs")
            self.assertEqual(evaluate.call_args.kwargs["host_available_bytes"], 8_192)
            self.assertEqual(evaluate.call_args.kwargs["measured_peak_bytes"], 3_000)
            self.assertEqual(evaluate.call_args.kwargs["requested_memory_bytes"], 2_048)
            retained = json.loads(
                (root / "output" / "resource-headroom-decision.json").read_text()
            )
            self.assertEqual(retained, result)
            self.assertFalse((root / "state").exists())

    def test_resource_evaluate_reports_unknown_for_tampered_environment_input(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            content = b'{"schema":"mncs.system-monitor.resource-sample.v1"}'
            environment = self._environment(root, content, digest="0" * 64)
            output = io.StringIO()
            with patch.dict(os.environ, environment), patch.object(
                cli.conditions, "evaluate_resource_headroom",
            ) as evaluate, redirect_stdout(output):
                result_code = cli.main(self._arguments())

            self.assertEqual(result_code, 0)
            result = json.loads(output.getvalue())
            self.assertEqual(result["condition"], "unknown")
            self.assertEqual(
                result["evidence"]["reason"],
                "environment-provider-input-invalid",
            )
            self.assertIsNone(result["input_artifact"])
            evaluate.assert_not_called()


def find_mncs() -> str | None:
    for candidate in (
        os.environ.get("MNCS_BIN"),
        os.environ.get("MNCS_BINARY"),
        str(WORKSPACE / "mncs-language" / "target" / "debug" / "mncs"),
    ):
        if candidate and Path(candidate).is_file():
            return candidate
    return None


MNCS = find_mncs()
LIBRARIES = [str(WORKSPACE / "mncs-test" / "native"),
             str(REPO / "native")]


def need_mncs(test):
    return unittest.skipIf(MNCS is None, "mncs binary unavailable")(test)


def open_policy() -> dict[str, Any]:
    return {"schema_version": "mncs.automation-policy/1",
            "allowed_target_kinds": ["mncs-test", "mncs-call", "doctor"],
            "program_roots": [], "doctor_binary": "", "mncs_binary": "",
            "max_automations": 256}


from typing import Any  # noqa: E402


class EngineCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="automation-test-"))
        self.state_dir = self.tmp / "state"
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def define(self, document: dict, now_ms: int = 1_000) -> str:
        clean = model.validate_definition(document, now_ms=now_ms)
        target = clean["target"]
        if target.get("program"):
            clean["target_accepted_digest"] = targets.program_digest(
                target["program"])
        else:
            clean["target_accepted_digest"] = None
        aid = model.automation_id(clean["name"])
        paths = store.ensure(self.state_dir)
        store.write_json(paths["definitions"] / f"{aid}.json", clean)
        store.write_json(paths["state"] / f"{aid}.json",
                         model.fresh_state(aid, clean["revision"]))
        return aid

    def tick(self, now_ms: int, **kwargs) -> dict:
        return engine.tick(state_dir=self.state_dir, mncs=MNCS,
                           now_ms=now_ms, policy=open_policy(), **kwargs)

    def occurrences(self, aid: str) -> list:
        return store.read_jsonl(
            self.state_dir / "occurrences" / f"{aid}.jsonl")

    def state(self, aid: str) -> dict:
        return store.read_json(self.state_dir / "state" / f"{aid}.json")

    def ping_target(self, **extra) -> dict:
        base: dict[str, Any] = {
            "kind": "mncs-call",
            "program": str(FIXTURES / "tiny.mncs"),
            "libraries": LIBRARIES,
            "module": "mncs.automation.fixture.tiny.v1",
            "function": "ping",
            "args": [{"integer": {"value": 41}}],
        }
        base.update(extra)
        return base

    def schedule_def(self, name: str, schedule: dict, **extra) -> dict:
        base: dict[str, Any] = {
            "schema_version": codes.DEFINITION_SCHEMA,
            "name": name,
            "trigger": {"kind": "schedule", "schedule": schedule},
            "target": self.ping_target(),
            "granted_capabilities": ["call:execute"],
        }
        base.update(extra)
        return base


class NativeRuntimeResolutionTests(unittest.TestCase):
    def test_workspace_toolchain_and_libraries_are_selected(self) -> None:
        with tempfile.TemporaryDirectory(prefix="automation-toolchain-") as raw:
            workspace = Path(raw)
            automation = workspace / "mncs-automation"
            automation.mkdir()
            language = workspace / "mncs-language"
            release = language / "target" / "release" / "mncs"
            debug = language / "target" / "debug" / "mncs"
            release.parent.mkdir(parents=True)
            debug.parent.mkdir(parents=True)
            release.touch()
            debug.touch()
            language_library = language / "library"
            language_library.mkdir()
            test_native = workspace / "mncs-test" / "native"
            test_native.mkdir(parents=True)

            with patch.object(native, "REPO_ROOT", automation), \
                    patch.dict(os.environ, {}, clear=True):
                self.assertEqual(native.find_mncs(), str(release))
                self.assertEqual(native.default_libraries(),
                                 [str(test_native), str(language_library)])
                release.unlink()
                self.assertEqual(native.find_mncs(), str(debug))

    @need_mncs
    def test_default_runtime_produces_native_tick_decision(self) -> None:
        decision = native.evaluate_tick(
            mncs=native.find_mncs(),
            sched_kind=codes.SCHED_INTERVAL,
            p1=0,
            p2=1_000,
            trig_kind=codes.TRIG_SCHEDULE,
            edge=codes.EDGE_RISING,
            prev_cond=codes.COND_FALSE,
            cond=codes.COND_FALSE,
            prev_seq=0,
            last_at_ms=0,
            now_ms=2_500,
            misfire=codes.MISFIRE_FIRE_NOW,
            bound=3,
            first=1,
        )
        self.assertFalse(decision["fire"])
        self.assertEqual(decision["reason"], codes.REASON_WAITING)
        self.assertEqual(decision["new_prev"], 3)
        self.assertEqual(decision["wakeup_ms"], 3_000)


class DefinitionTests(unittest.TestCase):
    def test_minimal_valid_definition(self) -> None:
        clean = model.validate_definition({
            "schema_version": codes.DEFINITION_SCHEMA,
            "name": "hourly-thing",
            "trigger": {"kind": "schedule",
                        "schedule": {"kind": "interval", "anchor_ms": 0,
                                     "period_ms": 3_600_000}},
            "target": {"kind": "mncs-test", "program": "/x/y.mncs"},
            "granted_capabilities": ["test:execute"]})
        self.assertEqual(clean["misfire"], "catch-up")
        self.assertNotIn("concurrency", clean)
        self.assertEqual(model.automation_id("hourly-thing")[:5], "auto-")
        self.assertEqual(
            model.occurrence_id("auto-abcdef12", 3, 42), "auto-abcdef12:r3:42")

    def test_rejects_bad_names_kinds_fields(self) -> None:
        base = {"schema_version": codes.DEFINITION_SCHEMA, "name": "ok-name",
                "trigger": {"kind": "schedule",
                            "schedule": {"kind": "interval", "anchor_ms": 0,
                                         "period_ms": 1000}},
                "target": {"kind": "mncs-test", "program": "/x"},
                "granted_capabilities": []}
        for mutate in (
            lambda d: d.update(name="Bad Name"),
            lambda d: d.update(name=""),
            lambda d: d["trigger"].update(kind="cron"),
            lambda d: d["trigger"]["schedule"].update(
                kind="interval", period_ms=0),
            lambda d: d["trigger"]["schedule"].update(
                kind="daily-local", tz="Mars/Olympus", hour=5, minute=0),
            lambda d: d["target"].update(kind="shell"),
            lambda d: d.update(granted_capabilities="all"),
            lambda d: d.update(surprise_field=1),
            lambda d: d["target"].update(
                args=[{"run": "rm -rf /"}]),
        ):
            document = json.loads(json.dumps(base))
            mutate(document)
            with self.assertRaises(DefinitionError, msg=str(mutate)):
                model.validate_definition(document)

    def test_resource_headroom_requires_exact_bounded_identities(self) -> None:
        base = {
            "kind": "resource-headroom",
            "path": "/tmp/monitor.json",
            "measurement_execution": "receipt-compiler-previous",
            "measurement_subject_identity": "a" * 64,
            "intent_identity": "compiler-intent-next",
            "requested_memory_bytes": 4096,
            "measurement_scale_percent": 125,
            "minimum_host_headroom_bytes": 1024,
            "max_age_ms": 60_000,
        }
        clean = model.validate_condition(base)
        self.assertEqual(clean["measurement_scale_percent"], 125)
        with self.assertRaises(DefinitionError):
            model.validate_condition({**base,
                "measurement_subject_identity": "A" * 64})
        with self.assertRaises(DefinitionError):
            model.validate_condition({**base,
                "measurement_scale_percent": 99})
        with self.assertRaises(DefinitionError):
            model.validate_condition({**base, "unowned_policy": True})

    def test_contract_fingerprints_cover_resource_condition_and_recovery(self) -> None:
        manifest = json.loads((REPO / ".mncs/project.json").read_text())
        provides = manifest["contracts"]["provides"]
        evaluation = next(item for item in provides
                          if item["contract"] == "automation-evaluation")
        occurrence = next(item for item in provides
                          if item["contract"] == "automation-occurrence")
        self.assertIn("tools/automation/conditions.py",
                      evaluation["fingerprint_sources"])
        self.assertIn("tools/automation/codes.py",
                      evaluation["fingerprint_sources"])
        self.assertIn("tools/automation/model.py",
                      evaluation["fingerprint_sources"])
        self.assertIn("tools/automation/engine.py",
                      occurrence["fingerprint_sources"])
        self.assertIn("tools/automation/conditions.py",
                      occurrence["fingerprint_sources"])

    def test_daily_local_needs_real_timezone(self) -> None:
        with self.assertRaises(DefinitionError):
            model.validate_definition({
                "schema_version": codes.DEFINITION_SCHEMA, "name": "tzt",
                "trigger": {"kind": "schedule",
                            "schedule": {"kind": "daily-local",
                                         "tz": "Not/AZone",
                                         "hour": 5, "minute": 0}},
                "target": {"kind": "mncs-test", "program": "/x"},
                "granted_capabilities": []})


class NativeCodeTests(unittest.TestCase):
    @need_mncs
    def test_codes_match_native(self) -> None:
        # sched_kind_code returns a bare u64, not a record.
        document = native.call_function(
            mncs=MNCS,
            program=str(REPO / "native" / "mncs" / "automation" / "schedule.mncs"),
            module="mncs.automation.schedule.v1",
            function="sched_kind_code",
            args=[{"finite": {"type": "SchedKind", "variant": "Interval"}}],
            libraries=LIBRARIES)
        returned = document["call"]["returned"][0]["integer"]["value"]
        self.assertEqual(returned, codes.SCHED_INTERVAL)
        for variant, expected in (("Pinned", codes.SCHED_PINNED),
                                  ("DailyUtc", codes.SCHED_DAILY_UTC),
                                  ("DailyLocal", codes.SCHED_DAILY_LOCAL)):
            document = native.call_function(
                mncs=MNCS,
                program=str(REPO / "native" / "mncs" / "automation" / "schedule.mncs"),
                module="mncs.automation.schedule.v1",
                function="sched_kind_code",
                args=[{"finite": {"type": "SchedKind", "variant": variant}}],
                libraries=LIBRARIES)
            self.assertEqual(document["call"]["returned"][0]["integer"]["value"],
                             expected)
        for variant, expected in (("False", codes.COND_FALSE),
                                  ("True", codes.COND_TRUE),
                                  ("Unknown", codes.COND_UNKNOWN)):
            document = native.call_function(
                mncs=MNCS,
                program=str(REPO / "native" / "mncs" / "automation" / "trigger.mncs"),
                module="mncs.automation.trigger.v1",
                function="cond_code",
                args=[{"finite": {"type": "CondValue", "variant": variant}}],
                libraries=LIBRARIES)
            self.assertEqual(document["call"]["returned"][0]["integer"]["value"],
                             expected)
        for function, expected in (("misfire_fire_now", codes.MISFIRE_FIRE_NOW),
                                   ("misfire_skip", codes.MISFIRE_SKIP),
                                   ("misfire_catch_up", codes.MISFIRE_CATCH_UP),
                                   ("misfire_mark_missed",
                                    codes.MISFIRE_MARK_MISSED)):
            document = native.call_function(
                mncs=MNCS,
                program=str(REPO / "native" / "mncs" / "automation" / "evaluation.mncs"),
                module="mncs.automation.evaluation.v1",
                function=function, args=[], libraries=LIBRARIES)
            self.assertEqual(document["call"]["returned"][0]["integer"]["value"],
                             expected)


class OneShotTests(EngineCase):
    @need_mncs
    def test_fires_once_then_completes_without_duplicates(self) -> None:
        aid = self.define(self.schedule_def(
            "smoke-oneshot", {"kind": "one-shot", "at_ms": 5_000}))
        early = self.tick(4_000, dry_run=True)
        self.assertEqual(early["evaluated"][0]["decision"], "wait")
        self.assertEqual(early["evaluated"][0]["wakeup_ms"], 5_000)
        self.assertEqual(self.occurrences(aid), [])
        fired = self.tick(5_001)
        first = fired["evaluated"][0]
        self.assertEqual(first["decision"], "fired")
        self.assertEqual(first["occurrence_id"], f"{aid}:r1:1")
        self.assertEqual(first["outcome"]["status"], "ok")
        again = self.tick(9_999)
        self.assertEqual(again["evaluated"][0]["decision"], "skipped")
        self.assertEqual(len(self.occurrences(aid)), 1)


class IntervalTests(EngineCase):
    @need_mncs
    def test_fire_now_records_missed_and_dedups(self) -> None:
        aid = self.define(self.schedule_def(
            "every-second", {"kind": "interval", "anchor_ms": 0,
                             "period_ms": 1_000}, misfire="fire-now"))
        first = self.tick(2_500)
        self.assertEqual(first["evaluated"][0]["decision"], "wait")
        self.assertEqual(self.state(aid)["prev_seq"], 3)
        report = self.tick(3_500)
        self.assertEqual(report["evaluated"][0]["decision"], "fired")
        self.assertEqual(report["evaluated"][0]["occurrence_id"],
                         f"{aid}:r1:4")
        # Downtime accrues exactly one missed-range marker, not one line
        # per sequence.
        report = self.tick(6_500)
        self.assertEqual(report["evaluated"][0]["occurrence_id"],
                         f"{aid}:r1:7")
        markers = [record for record in self.occurrences(aid)
                   if record["decision"] == "missed"]
        self.assertEqual(len(markers), 1)
        self.assertEqual((markers[0]["missed_from"],
                          markers[0]["missed_to"],
                          markers[0]["missed_count"]), (5, 6, 2))
        repeat = self.tick(6_500)
        self.assertEqual(repeat["evaluated"][0]["decision"], "wait")
        self.assertEqual(len([record for record in self.occurrences(aid)
                              if record["decision"] == "fired"]), 2)

    @need_mncs
    def test_catch_up_drains_one_per_tick(self) -> None:
        aid = self.define(self.schedule_def(
            "catcher", {"kind": "interval", "anchor_ms": 0,
                        "period_ms": 1_000},
            misfire="catch-up", catchup_bound=3))
        self.assertEqual(self.tick(8_500)["evaluated"][0]["decision"],
                         "wait")
        self.assertEqual(self.state(aid)["prev_seq"], 9)
        first = self.tick(12_500)
        self.assertEqual(first["evaluated"][0]["occurrence_id"],
                         f"{aid}:r1:11")
        second = self.tick(12_500)
        self.assertEqual(second["evaluated"][0]["occurrence_id"],
                         f"{aid}:r1:12")
        seqs = sorted(record["seq"] for record in self.occurrences(aid)
                      if record["decision"] == "fired")
        self.assertEqual(seqs, [11, 12])
        markers = [record for record in self.occurrences(aid)
                   if record["decision"] == "missed"]
        self.assertEqual((markers[0]["missed_from"],
                          markers[0]["missed_to"]), (10, 10))

    @need_mncs
    def test_skip_policy_advances_without_firing(self) -> None:
        aid = self.define(self.schedule_def(
            "skipper", {"kind": "interval", "anchor_ms": 0,
                        "period_ms": 1_000}, misfire="skip"))
        self.assertEqual(self.tick(5_500)["evaluated"][0]["decision"],
                         "wait")
        report = self.tick(6_500)
        self.assertEqual(report["evaluated"][0]["decision"], "wait")
        self.assertEqual(report["evaluated"][0]["reason_name"],
                         "misfire-skipped")
        markers = [record for record in self.occurrences(aid)
                   if record["decision"] == "missed"]
        self.assertEqual(len(markers), 1)
        self.assertEqual((markers[0]["missed_from"],
                          markers[0]["missed_to"]), (7, 7))
        self.assertEqual(self.state(aid)["prev_seq"], 7)


class LifecycleTests(EngineCase):
    @need_mncs
    def test_disable_never_fires_then_resumes(self) -> None:
        aid = self.define(self.schedule_def(
            "pausable", {"kind": "interval", "anchor_ms": 0,
                         "period_ms": 1_000}, lifecycle="paused"))
        report = self.tick(5_000)
        self.assertEqual(report["evaluated"][0]["decision"], "skipped")
        self.assertEqual(self.occurrences(aid), [])
        paths = store.ensure(self.state_dir)
        definition = store.read_json(
            paths["definitions"] / f"{aid}.json")
        definition["lifecycle"] = "active"
        store.write_json(paths["definitions"] / f"{aid}.json", definition)
        # Paused time accrues no history, like blocked time: the resume
        # tick aligns instead of backfilling, then firing resumes.
        report = self.tick(5_000)
        self.assertEqual(report["evaluated"][0]["decision"], "wait")
        report = self.tick(6_000)
        self.assertEqual(report["evaluated"][0]["decision"], "fired")
        self.assertEqual(report["evaluated"][0]["occurrence_id"],
                         f"{aid}:r1:7")

    @need_mncs
    def test_expiry_is_terminal(self) -> None:
        aid = self.define(self.schedule_def(
            "short-lived", {"kind": "interval", "anchor_ms": 0,
                            "period_ms": 1_000}, expires_ms=2_000))
        report = self.tick(3_000)
        self.assertEqual(report["evaluated"][0]["decision"], "terminal")
        records = self.occurrences(aid)
        self.assertEqual(records[-1]["decision"], "terminal")


class WatchTests(EngineCase):
    def _watch_def(self, name: str, path: str, edge: str = "rising",
                   **extra) -> dict:
        base: dict[str, Any] = {
            "schema_version": codes.DEFINITION_SCHEMA,
            "name": name,
            "trigger": {"kind": "watch",
                        "watch": {"cadence_ms": 60_000, "edge": edge,
                                  "condition": {"kind": "path-changed",
                                                "path": path}}},
            "target": self.ping_target(),
            "granted_capabilities": ["call:execute"],
        }
        base.update(extra)
        return base

    @need_mncs
    def test_watch_wakeup_preserves_large_deadlines(self) -> None:
        decision = native.evaluate_tick(
            mncs=MNCS, edge=0, prev_cond=0, cond=2, prev_seq=1,
            now_ms=1000, cadence_ms=2**63 - 1)
        self.assertEqual(decision["wakeup_ms"], 2**63 + 999)

    @need_mncs
    def test_watch_decision_failure_preserves_baseline(self) -> None:
        watched = self.tmp / "sample"
        watched.write_bytes(b"a")
        aid = self.define(self._watch_def("retry-watch", str(watched)))
        self.assertEqual(self.tick(1_000)["evaluated"][0]["decision"], "wait")
        watched.write_bytes(b"b")
        with patch.object(native, "watch_condition", side_effect=native.NativeError("unavailable")):
            result = self.tick(2_000)["evaluated"][0]
        self.assertEqual(result["decision"], "error")
        self.assertEqual(self.occurrences(aid), [])
        self.assertEqual(self.tick(3_000)["evaluated"][0]["decision"], "fired")
        self.assertEqual(len(self.occurrences(aid)), 1)

    @need_mncs
    def test_rising_edge_fires_once_per_change(self) -> None:
        watched = self.tmp / "watched.txt"
        watched.write_text("v1", encoding="utf-8")
        aid = self.define(self._watch_def("watcher", str(watched)))
        self.assertEqual(self.tick(1_000)["evaluated"][0]["decision"], "wait")
        watched.write_text("v2", encoding="utf-8")
        fired = self.tick(2_000)
        self.assertEqual(fired["evaluated"][0]["decision"], "fired")
        self.assertEqual(fired["evaluated"][0]["occurrence_id"],
                         f"{aid}:r1:1")
        self.assertEqual(self.tick(3_000)["evaluated"][0]["decision"], "wait")
        self.assertEqual(len(self.occurrences(aid)), 1)

    @need_mncs
    def test_while_true_fires_every_tick(self) -> None:
        # Level-triggered firing needs a condition that stays true;
        # path-changed is pulse-like by design, so use test-verdict.
        aid = self.define({
            "schema_version": codes.DEFINITION_SCHEMA, "name": "level",
            "trigger": {"kind": "watch",
                        "watch": {"cadence_ms": 60_000, "edge": "while-true",
                                  "condition": {
                                      "kind": "test-verdict",
                                      "program": str(
                                          FIXTURES / "cond_true.mncs"),
                                      "libraries": LIBRARIES}}},
            "target": self.ping_target(),
            "granted_capabilities": ["call:execute"]})
        self.tick(1_000)
        self.tick(2_000)
        fired = [record for record in self.occurrences(aid)
                 if record["decision"] == "fired"]
        self.assertEqual([record["seq"] for record in fired], [1, 2])

    @need_mncs
    def test_unknown_condition_never_fires(self) -> None:
        aid = self.define(self._watch_def(
            "ghost", str(self.tmp / "missing.txt")))
        report = self.tick(1_000)
        self.assertEqual(report["evaluated"][0]["decision"], "wait")
        self.assertEqual(report["evaluated"][0]["reason_name"],
                         "cond-unknown")
        self.assertEqual(self.occurrences(aid), [])

    @need_mncs
    def test_test_verdict_true_and_false(self) -> None:
        aid = self.define({
            "schema_version": codes.DEFINITION_SCHEMA, "name": "verdict",
            "trigger": {"kind": "watch",
                        "watch": {"cadence_ms": 60_000, "edge": "rising",
                                  "condition": {
                                      "kind": "test-verdict",
                                      "program": str(
                                          FIXTURES / "cond_true.mncs"),
                                      "libraries": LIBRARIES}}},
            "target": self.ping_target(),
            "granted_capabilities": ["call:execute"]})
        report = self.tick(1_000)
        self.assertEqual(report["evaluated"][0]["decision"], "fired")
        aid2 = self.define({
            "schema_version": codes.DEFINITION_SCHEMA, "name": "verdict-f",
            "trigger": {"kind": "watch",
                        "watch": {"cadence_ms": 60_000, "edge": "rising",
                                  "condition": {
                                      "kind": "test-verdict",
                                      "program": str(
                                          FIXTURES / "cond_false.mncs"),
                                      "libraries": LIBRARIES}}},
            "target": self.ping_target(),
            "granted_capabilities": ["call:execute"]})
        report = self.tick(2_000)
        second = [item for item in report["evaluated"]
                  if item["name"] == "verdict-f"][0]
        self.assertEqual(second["decision"], "wait")
        self.assertEqual(second["reason_name"], "cond-false")

    @need_mncs
    def test_resource_headroom_defers_then_fires_with_retained_measurement(self) -> None:
        monitor = self.tmp / "monitor.json"
        execution = "forge-receipt-compiler-selftest-previous"
        subject = "a" * 64
        condition = {
            "kind": "resource-headroom",
            "path": str(monitor),
            "measurement_execution": execution,
            "measurement_subject_identity": subject,
            "intent_identity": "compiler-intent-followup-closure",
            "requested_memory_bytes": 3500,
            "measurement_scale_percent": 125,
            "minimum_host_headroom_bytes": 256,
            "max_age_ms": 60_000,
        }

        def write_projection(observed_at: int, available: int) -> None:
            monitor.write_text(json.dumps({
                "schema": "mncs.system-monitor.snapshot.v1",
                "observed_at": observed_at,
                "host": {"memory_available_bytes": available},
                "execution_records": {
                    "schema": "mncs.system-monitor.execution-records.v1",
                    "records": [{
                        "execution": execution,
                        "source": "forge_receipt",
                        "subject_record_id": "compiler-selftest-previous",
                        "subject_identity": subject,
                        "resource_envelope": {
                            "declared": True,
                            "memory_max_bytes": 4096,
                        },
                        "resource_observations": {
                            "cgroup_memory_peak_bytes": 3000,
                        },
                    }],
                },
            }), encoding="utf-8")

        write_projection(10_000, 4_000)
        aid = self.define({
            "schema_version": codes.DEFINITION_SCHEMA,
            "name": "resource-feedback",
            "trigger": {"kind": "watch", "watch": {
                "cadence_ms": 1_000, "edge": "rising",
                "condition": condition,
            }},
            "target": self.ping_target(),
            "granted_capabilities": ["call:execute"],
        })

        def production_tick(now_ms: int) -> dict[str, Any]:
            return engine.tick(
                state_dir=self.state_dir, mncs=native.find_mncs(),
                now_ms=now_ms, policy=open_policy())

        deferred = production_tick(10_000)["evaluated"][0]
        self.assertEqual(deferred["decision"], "wait")
        self.assertEqual(deferred["condition_observation"]["status"], "defer")
        self.assertEqual(deferred["condition_observation"]["required_memory_bytes"], 3750)

        write_projection(15_000, 8_192)
        admitted = production_tick(15_000)["evaluated"][0]
        self.assertEqual(admitted["decision"], "fired")
        occurrence = self.occurrences(aid)[-1]
        evidence = occurrence["condition_observation"]
        self.assertEqual(evidence["measurement_execution"], execution)
        self.assertEqual(evidence["measurement_subject_identity"], subject)
        self.assertEqual(evidence["measured_peak_bytes"], 3000)
        self.assertEqual(evidence["scaled_measurement_bytes"], 3750)
        self.assertEqual(evidence["intent_identity"], "compiler-intent-followup-closure")
        self.assertEqual(evidence["host_available_bytes"], 8192)

    def test_resource_headroom_preserves_unknown_for_stale_or_wrong_identity(self) -> None:
        from automation.conditions import evaluate_resource_headroom

        path = self.tmp / "monitor.json"
        path.write_text(json.dumps({
            "schema": "mncs.system-monitor.snapshot.v1",
            "observed_at": 1_000,
            "host": {"memory_available_bytes": 8192},
            "execution_records": {
                "schema": "mncs.system-monitor.execution-records.v1",
                "records": [{
                    "execution": "receipt-one",
                    "source": "forge_receipt",
                    "subject_record_id": "compiler-task",
                    "subject_identity": "b" * 64,
                    "resource_envelope": {"declared": True,
                                          "memory_max_bytes": 4096},
                    "resource_observations": {
                        "cgroup_memory_peak_bytes": 3000,
                    },
                }],
            },
        }), encoding="utf-8")
        arguments = {
            "path": str(path),
            "measurement_execution": "receipt-one",
            "measurement_subject_identity": "a" * 64,
            "intent_identity": "compiler-intent-next",
            "requested_memory_bytes": 2000,
            "measurement_scale_percent": 125,
            "minimum_host_headroom_bytes": 0,
            "max_age_ms": 10_000,
        }
        wrong_arguments = {
            **arguments,
            "measurement_subject_identity": "b" * 64,
        }
        wrong_subject, wrong_evidence = evaluate_resource_headroom(
            **arguments, now_ms=2_000)
        self.assertEqual(wrong_subject, codes.COND_UNKNOWN)
        self.assertEqual(wrong_evidence["reason"],
                         "measurement-subject-identity-mismatch")

        stale, stale_evidence = evaluate_resource_headroom(
            **wrong_arguments, now_ms=20_000)
        self.assertEqual(stale, codes.COND_UNKNOWN)
        self.assertEqual(stale_evidence["reason"],
                         "monitor-observation-stale-or-in-future")

    def test_resource_headroom_consumes_privacy_minimized_resource_sample(self) -> None:
        from automation.conditions import evaluate_resource_headroom

        path = self.tmp / "resource-sample.json"
        sample = {
            "schema": "mncs.system-monitor.resource-sample.v1",
            "observed_at": 10_000,
            "host": {
                "memory_available_bytes": 8_192,
                "memory_available_status": "observed",
            },
            "execution_records": {
                "schema": "mncs.system-monitor.execution-records.v1",
                "records": [{
                    "execution": "forge-resource-sample-one",
                    "source": "forge_receipt",
                    "subject_record_id": "compiler-task-before-next-run",
                    "subject_identity": "d" * 64,
                    "resource_envelope": {
                        "declared": True,
                        "memory_max_bytes": 4_096,
                    },
                    "resource_observations": {
                        "cgroup_memory_peak_bytes": 3_000,
                    },
                }],
            },
        }
        path.write_text(json.dumps(sample), encoding="utf-8")
        arguments = {
            "path": str(path),
            "measurement_execution": "forge-resource-sample-one",
            "measurement_subject_identity": "d" * 64,
            "intent_identity": "compiler-resource-followup",
            "requested_memory_bytes": 3_500,
            "measurement_scale_percent": 125,
            "minimum_host_headroom_bytes": 256,
            "max_age_ms": 60_000,
        }
        decision, evidence = evaluate_resource_headroom(
            **arguments, now_ms=15_000)
        self.assertEqual(decision, codes.COND_TRUE)
        self.assertEqual(evidence["measurement_execution"],
                         "forge-resource-sample-one")
        self.assertEqual(evidence["scaled_measurement_bytes"], 3_750)
        self.assertEqual(evidence["remaining_after_reserve_bytes"], 4_186)

        records = sample["execution_records"]
        for patch_fields, reason in [
            ({"observed_at": True}, "monitor-observation-time-unavailable"),
            ({"observed_at": 2**63}, "monitor-observation-time-unavailable"),
            ({"execution_records": {**records, "records": records["records"] * 2}},
             "measurement-execution-missing-or-ambiguous"),
            ({"execution_records": {**records, "records": None}},
             "forge-execution-records-malformed"),
        ]:
            with self.subTest(reason=reason):
                condition, rejected = evaluate_resource_headroom(
                    **arguments, document={**sample, **patch_fields}, now_ms=15_000)
                self.assertEqual(condition, codes.COND_UNKNOWN)
                self.assertEqual(rejected["reason"], reason)
                self.assertNotIn("required_memory_bytes", rejected)

        sample["host"]["memory_available_status"] = "unknown"
        path.write_text(json.dumps(sample), encoding="utf-8")
        unknown, unknown_evidence = evaluate_resource_headroom(
            **arguments, now_ms=15_000)
        self.assertEqual(unknown, codes.COND_UNKNOWN)
        self.assertEqual(unknown_evidence["reason"],
                         "host-memory-availability-not-observed")

    @need_mncs
    def test_resource_headroom_crash_recovery_keeps_decision_evidence(self) -> None:
        monitor = self.tmp / "monitor-crash.json"
        execution = "forge-receipt-resource-crash"
        subject = "c" * 64
        monitor.write_text(json.dumps({
            "schema": "mncs.system-monitor.snapshot.v1",
            "observed_at": 10_000,
            "host": {"memory_available_bytes": 16_384},
            "execution_records": {
                "schema": "mncs.system-monitor.execution-records.v1",
                "records": [{
                    "execution": execution,
                    "source": "forge_receipt",
                    "subject_record_id": "compiler-task-before-crash",
                    "subject_identity": subject,
                    "resource_envelope": {
                        "declared": True,
                        "memory_max_bytes": 8192,
                    },
                    "resource_observations": {
                        "cgroup_memory_peak_bytes": 4096,
                    },
                }],
            },
        }), encoding="utf-8")
        aid = self.define({
            "schema_version": codes.DEFINITION_SCHEMA,
            "name": "resource-crash-recovery",
            "trigger": {"kind": "watch", "watch": {
                "cadence_ms": 1_000, "edge": "rising",
                "condition": {
                    "kind": "resource-headroom",
                    "path": str(monitor),
                    "measurement_execution": execution,
                    "measurement_subject_identity": subject,
                    "intent_identity": "compiler-intent-before-crash",
                    "requested_memory_bytes": 5000,
                    "measurement_scale_percent": 125,
                    "minimum_host_headroom_bytes": 1024,
                    "max_age_ms": 60_000,
                },
            }},
            "target": self.ping_target(),
            "granted_capabilities": ["call:execute"],
        })

        with patch("automation.targets.execute", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.tick(10_000)
        pending = self.state(aid)["pending"]
        observation = pending["condition_observation"]
        self.assertEqual(observation["measurement_execution"], execution)
        self.assertEqual(observation["measured_peak_bytes"], 4096)

        recovered = engine.recover(state_dir=self.state_dir)
        self.assertEqual(recovered[0]["outcome"]["status"], "unknown")
        self.assertEqual(recovered[0]["condition_observation"], observation)
        occurrence = self.occurrences(aid)[-1]
        self.assertEqual(occurrence["decision"], "unknown")
        self.assertEqual(occurrence["condition_observation"], observation)


class DryRunPurityTests(EngineCase):
    @need_mncs
    def test_dry_run_persists_nothing(self) -> None:
        aid = self.define(self.schedule_def(
            "pure", {"kind": "interval", "anchor_ms": 0,
                     "period_ms": 1_000}))
        before = self.state(aid)
        self.tick(5_500, dry_run=True)
        self.tick(5_500, dry_run=True)
        self.assertEqual(self.state(aid), before)
        self.assertEqual(self.occurrences(aid), [])


class NoExecuteTests(EngineCase):
    @need_mncs
    def test_observe_without_acting_loses_nothing(self) -> None:
        aid = self.define(self.schedule_def(
            "observer", {"kind": "one-shot", "at_ms": 5_000}))
        report = self.tick(5_500, execute=False)
        first = report["evaluated"][0]
        self.assertEqual(first["decision"], "would-fire")
        self.assertEqual(first["occurrence_id"], f"{aid}:r1:1")
        self.assertEqual(self.occurrences(aid), [])
        self.assertEqual(self.state(aid)["prev_seq"], 0)
        report = self.tick(5_500)
        self.assertEqual(report["evaluated"][0]["occurrence_id"],
                         f"{aid}:r1:1")
        self.assertEqual(report["evaluated"][0]["decision"], "fired")


class RecoveryTests(EngineCase):
    @need_mncs
    def test_crash_pending_becomes_unknown_without_refire(self) -> None:
        aid = self.define(self.schedule_def(
            "fragile", {"kind": "interval", "anchor_ms": 0,
                        "period_ms": 1_000}))
        self.tick(500)
        paths = store.ensure(self.state_dir)
        state = self.state(aid)
        state["pending"] = {"occurrence_id": f"{aid}:r1:99", "seq": 99,
                            "trigger_kind": "schedule",
                            "invocation_id": f"{aid}:r1:99:i0",
                            "started_ms": 600}
        store.write_json(paths["state"] / f"{aid}.json", state)
        markers = engine.recover(state_dir=self.state_dir)
        self.assertEqual(len(markers), 1)
        self.assertEqual(markers[0]["outcome"]["status"], "unknown")
        self.assertEqual(markers[0]["occurrence_id"], f"{aid}:r1:99")
        report = self.tick(1_500)
        records = self.occurrences(aid)
        crashed = [record for record in records
                   if record["occurrence_id"] == f"{aid}:r1:99"]
        self.assertEqual(len(crashed), 1)
        self.assertEqual(crashed[0]["decision"], "unknown")
        self.assertTrue(all(record["decision"] != "fired" for record in crashed))
        fired = [record for record in records
                 if record["decision"] == "fired"]
        self.assertEqual([record["occurrence_id"] for record in fired],
                         [f"{aid}:r1:2"])
        self.assertIsNone(self.state(aid)["pending"])

    @need_mncs
    def test_restart_keeps_future_semantics(self) -> None:
        aid = self.define(self.schedule_def(
            "steady", {"kind": "interval", "anchor_ms": 0,
                       "period_ms": 1_000}))
        self.tick(1_500)
        before = self.state(aid)
        # "Restart": fresh engine view over the same directory.
        report = self.tick(2_500)
        self.assertEqual(report["evaluated"][0]["decision"], "fired")
        self.assertEqual(report["evaluated"][0]["occurrence_id"],
                         f"{aid}:r1:3")
        self.assertEqual(self.state(aid)["prev_seq"], 3)
        self.assertGreaterEqual(self.state(aid)["prev_seq"],
                                before["prev_seq"])


class StaleAndAuthTests(EngineCase):
    @need_mncs
    def test_changed_program_blocks_once_then_revalidates(self) -> None:
        program = self.tmp / "mutable.mncs"
        shutil.copy(FIXTURES / "tiny.mncs", program)
        target = self.ping_target(program=str(program), libraries=LIBRARIES,
                                  module="mncs.automation.fixture.tiny.v1")
        aid = self.define(self.schedule_def("mutable", {
            "kind": "interval", "anchor_ms": 0, "period_ms": 1_000},
            target=target,
            granted_capabilities=["call:execute"]))
        program.write_text(program.read_text(encoding="utf-8") + "\n",
                           encoding="utf-8")
        first = self.tick(1_500)
        self.assertEqual(first["evaluated"][0]["decision"], "blocked")
        second = self.tick(1_600)
        blocked = [record for record in self.occurrences(aid)
                   if record["decision"] == "blocked"]
        self.assertEqual(len(blocked), 1)
        paths = store.ensure(self.state_dir)
        definition = store.read_json(
            paths["definitions"] / f"{aid}.json")
        definition["target_accepted_digest"] = targets.program_digest(
            str(program))
        definition["revision"] += 1
        store.write_json(paths["definitions"] / f"{aid}.json", definition)
        # Blocked time accrues no history: the first tick after
        # revalidation aligns instead of backfilling.
        self.assertEqual(self.tick(1_700)["evaluated"][0]["decision"],
                         "wait")
        third = self.tick(2_700)
        self.assertEqual(third["evaluated"][0]["decision"], "fired")
        self.assertEqual(third["evaluated"][0]["occurrence_id"],
                         f"{aid}:r2:3")

    @need_mncs
    def test_missing_capability_blocks(self) -> None:
        aid = self.define(self.schedule_def(
            "unauthorized", {"kind": "interval", "anchor_ms": 0,
                             "period_ms": 1_000},
            granted_capabilities=[]))
        report = self.tick(1_500)
        self.assertEqual(report["evaluated"][0]["decision"], "blocked")
        self.assertEqual(self.occurrences(aid)[0]["decision"], "blocked")

    @need_mncs
    def test_policy_can_deny_target_kind(self) -> None:
        aid = self.define(self.schedule_def(
            "denied", {"kind": "interval", "anchor_ms": 0,
                       "period_ms": 1_000}))
        policy = open_policy()
        policy["allowed_target_kinds"] = ["doctor"]
        report = engine.tick(state_dir=self.state_dir, mncs=MNCS,
                             now_ms=1_500, policy=policy)
        self.assertEqual(report["evaluated"][0]["decision"], "blocked")


class SerializationTests(EngineCase):
    @need_mncs
    def test_overlap_is_impossible_by_construction(self) -> None:
        # The engine holds the state lock across evaluate+execute, so a
        # second tick at the same instant is a dedup no-op, never a
        # second invocation. No overlap policy is needed single-node.
        aid = self.define(self.schedule_def(
            "serial", {"kind": "interval", "anchor_ms": 0,
                       "period_ms": 1_000}, misfire="fire-now"))
        self.tick(1_500)
        self.tick(2_500)
        self.tick(2_500)
        fired = [record for record in self.occurrences(aid)
                 if record["decision"] == "fired"]
        self.assertEqual(len(fired), 1)
        state = self.state(aid)
        self.assertNotIn("active", state)
        self.assertNotIn("coalesced", state)


class UpdateDeleteTests(EngineCase):
    @need_mncs
    def test_update_bumps_revision_and_restarts_history(self) -> None:
        import argparse
        from automation import cli
        aid = self.define(self.schedule_def(
            "evolving", {"kind": "interval", "anchor_ms": 0,
                         "period_ms": 1_000}))
        self.tick(1_500)
        self.tick(2_500)
        updated = self.schedule_def(
            "evolving", {"kind": "interval", "anchor_ms": 0,
                         "period_ms": 5_000})
        update_file = self.tmp / "update.json"
        update_file.write_text(json.dumps(updated), encoding="utf-8")
        args = argparse.Namespace(state_dir=str(self.state_dir),
                                  mncs=None, now_ms=3_000, name="evolving",
                                  file=str(update_file))
        self.assertEqual(cli.cmd_update(args), 0)
        report = self.tick(6_000)
        self.assertEqual(report["evaluated"][0]["decision"], "wait")
        report = self.tick(11_000)
        fired = [record for record in self.occurrences(aid)
                 if record["decision"] == "fired"]
        revisions = {record["occurrence_id"].split(":")[1] for record in fired}
        self.assertEqual(revisions, {"r1", "r2"})
        self.assertEqual(report["evaluated"][0]["occurrence_id"],
                         f"{aid}:r2:3")

    @need_mncs
    def test_delete_preserves_history(self) -> None:
        aid = self.define(self.schedule_def(
            "doomed", {"kind": "interval", "anchor_ms": 0,
                       "period_ms": 1_000}))
        self.tick(1_500)
        self.tick(2_500)
        paths = store.ensure(self.state_dir)
        (paths["definitions"] / f"{aid}.json").unlink()
        self.assertTrue(
            (paths["occurrences"] / f"{aid}.jsonl").exists())


class TimezoneTests(EngineCase):
    @need_mncs
    def test_daily_local_fires_on_local_days(self) -> None:
        # 2026-06-01 04:59 Alaska time (AKDT, UTC-8).
        before = 1_780_318_740_000
        aid = self.define(self.schedule_def(
            "anchorage-five", {"kind": "daily-local",
                               "tz": "America/Anchorage",
                               "hour": 5, "minute": 0}), now_ms=before)
        report = self.tick(before, dry_run=True)
        self.assertEqual(report["evaluated"][0]["decision"], "wait")
        # 2026-06-01 05:01 Alaska time.
        report = self.tick(before + 120_000)
        self.assertEqual(report["evaluated"][0]["decision"], "fired")
        occurrence = self.occurrences(aid)[-1]
        self.assertEqual(occurrence["scheduled_at_ms"], 1_780_318_800_000)
        self.assertEqual(report["evaluated"][0]["lifecycle"], "active")
        next_day = self.tick(before + 86_400_000 + 120_000)
        self.assertEqual(next_day["evaluated"][0]["decision"], "fired")
        serials = [record["seq"] for record in self.occurrences(aid)
                   if record["decision"] == "fired"]
        self.assertEqual(serials, [occurrence["seq"], occurrence["seq"] + 1])

    @need_mncs
    def test_daily_utc_uses_minute_of_day(self) -> None:
        aid = self.define(self.schedule_def(
            "utc-five", {"kind": "daily-utc", "hour": 5, "minute": 0}))
        report = self.tick(4_999 * 3_600_000, dry_run=True)
        self.assertEqual(report["evaluated"][0]["wakeup_ms"],
                         209 * 86_400_000 + 18_000_000)


class DstPolicyTests(unittest.TestCase):
    def test_spring_forward_gap_shifts_to_first_valid(self) -> None:
        import datetime
        from automation import tzbridge
        # 2026-03-08 02:30 does not exist in America/Anchorage.
        utc_ms, note = tzbridge.resolve_wall_time(
            "America/Anchorage", datetime.date(2026, 3, 8), 2, 30)
        self.assertEqual(note, "gap-shifted-forward")
        back = datetime.datetime.fromtimestamp(
            utc_ms / 1000, tz=datetime.timezone.utc).astimezone(
            __import__("zoneinfo").ZoneInfo("America/Anchorage"))
        self.assertEqual((back.hour, back.minute), (3, 0))

    def test_fall_back_overlap_takes_first(self) -> None:
        import datetime
        from zoneinfo import ZoneInfo
        from automation import tzbridge
        # 2026-11-01 01:30 happens twice; take the first (AKDT side).
        utc_ms, note = tzbridge.resolve_wall_time(
            "America/Anchorage", datetime.date(2026, 11, 1), 1, 30)
        self.assertEqual(note, "overlap-first")
        first = datetime.datetime(2026, 11, 1, 1, 30, fold=0,
                                  tzinfo=ZoneInfo("America/Anchorage"))
        self.assertEqual(utc_ms, int(first.timestamp() * 1000))

    def test_daily_recurrence_crosses_spring_forward(self) -> None:
        import datetime
        from automation import tzbridge
        # Day before the gap, 02:30 local: next firing shifts to 03:00.
        before = int(datetime.datetime(
            2026, 3, 7, 3, 0,
            tzinfo=__import__("zoneinfo").ZoneInfo(
                "America/Anchorage")).timestamp() * 1000)
        resolved = tzbridge.next_daily_local(
            tz_name="America/Anchorage", hour=2, minute=30,
            after_utc_ms=before)
        self.assertEqual(resolved["note"], "gap-shifted-forward")
        self.assertEqual(resolved["local_date"], "2026-03-08")


class PropertyTests(EngineCase):
    @need_mncs
    def test_generated_schedules_stay_monotonic_and_bounded(self) -> None:
        random.seed(20260926)
        for trial in range(5):
            period = random.choice([1_000, 60_000, 3_600_000])
            bound = random.choice([0, 1, 3])
            aid = self.define(self.schedule_def(
                f"prop-{trial}", {"kind": "interval", "anchor_ms": 0,
                                  "period_ms": period},
                misfire="catch-up", catchup_bound=bound))
            now = 0
            for _ in range(3):
                now += random.choice([0, period // 2, period * 2,
                                      period * 5])
                self.tick(now)
            fired = [record["seq"] for record in self.occurrences(aid)
                     if record["decision"] == "fired"]
            self.assertEqual(fired, sorted(fired))
            self.assertEqual(len(set(
                record["occurrence_id"] for record in self.occurrences(aid)
                if record["decision"] == "fired"), ), len(fired))
            state = self.state(aid)
            self.assertGreaterEqual(state["prev_seq"],
                                    max(fired) if fired else 0)


def find_doctor() -> str | None:
    for candidate in (
        os.environ.get("MNCS_DOCTOR_BIN"),
        str(WORKSPACE / "mncs-doctor" / "target" / "debug" / "mncs-doctor"),
    ):
        if candidate and Path(candidate).is_file():
            return candidate
    return None


DOCTOR = find_doctor()


def need_doctor(test):
    return unittest.skipIf(DOCTOR is None, "mncs-doctor binary unavailable")(test)


class DoctorTargetTests(EngineCase):
    @need_doctor
    @need_mncs
    def test_readonly_doctor_check_handoff(self) -> None:
        os.environ["MNCS_DOCTOR_BIN"] = DOCTOR
        try:
            aid = self.define({
                "schema_version": codes.DEFINITION_SCHEMA,
                "name": "doctor-proof",
                "trigger": {"kind": "schedule",
                            "schedule": {"kind": "one-shot", "at_ms": 5_000}},
                "target": {"kind": "doctor", "root": str(REPO),
                           "libraries": LIBRARIES,
                           "timeout_s": 300},
                "granted_capabilities": ["doctor:read"]})
            report = self.tick(5_001)
            first = report["evaluated"][0]
            self.assertEqual(first["decision"], "fired")
            outcome = first["outcome"]
            self.assertEqual(outcome["status"], "ok")
            self.assertIn("finding_count", outcome)
            self.assertTrue(Path(outcome["result_artifact"]).is_file())
        finally:
            os.environ.pop("MNCS_DOCTOR_BIN", None)


def find_environment_repo() -> str | None:
    for candidate in (
        os.environ.get("MNCS_ENVIRONMENT_REPO"),
        str(WORKSPACE / "mncs-environment"),
    ):
        if candidate and Path(candidate, "scripts",
                              "mncs-env").is_file():
            return candidate
    return None


ENVIRONMENT_REPO = find_environment_repo()


def need_environment(test):
    return unittest.skipIf(ENVIRONMENT_REPO is None,
                           "mncs-environment checkout unavailable")(test)


class EnvironmentReconcileTargetTests(EngineCase):
    def test_target_defaults_to_reconcile_capability(self) -> None:
        clean = model.validate_target({
            "kind": "environment-reconcile",
            "environment_repo": "/x/mncs-environment",
            "state_dir": "/x/state"})
        self.assertEqual(clean["required_capabilities"],
                         ["environment:reconcile"])

    def test_policy_admits_and_denies_reconcile_kind(self) -> None:
        from automation import targets as targets_mod
        target = {"kind": "environment-reconcile",
                  "environment_repo": "/x/mncs-environment",
                  "state_dir": "/x/state", "workspace": "",
                  "timeout_s": 120,
                  "required_capabilities": ["environment:reconcile"]}
        policy = open_policy()
        policy["allowed_target_kinds"] = ["environment-reconcile"]
        targets_mod.check_policy(target=target, policy=policy,
                                 mncs_bin="mncs")
        policy["allowed_target_kinds"] = ["doctor"]
        with self.assertRaises(targets_mod.TargetError):
            targets_mod.check_policy(target=target, policy=policy,
                                     mncs_bin="mncs")

    def test_environment_rpc_denials_remain_unknown_with_diagnostics(self) -> None:
        import subprocess

        from automation import targets as targets_mod

        environment_repo = self.tmp / "environment"
        entry = environment_repo / "scripts" / "mncs-env"
        entry.parent.mkdir(parents=True)
        entry.write_text("test placeholder\n", encoding="utf-8")
        target = {
            "kind": "environment-reconcile",
            "environment_repo": str(environment_repo),
            "state_dir": str(self.tmp / "env-state"),
            "workspace": str(self.tmp),
            "timeout_s": 1,
        }

        for code in ("authority-denied", "operation-unavailable"):
            with self.subTest(code=code):
                diagnostics = {
                    "code": code,
                    "transport": "mncs-control-environment-rpc",
                    "publication_completed": False,
                    "next": "inspect the structured Environment diagnostic",
                }
                response = {
                    "error": "Environment operation is not admitted",
                    "diagnostics": diagnostics,
                }
                completed = subprocess.CompletedProcess(
                    args=["mncs-env", "reconciler"], returncode=3,
                    stdout=json.dumps(response), stderr="",
                )
                with patch("subprocess.run", return_value=completed):
                    outcome = targets_mod._execute_environment_reconcile(
                        target=target,
                        artifacts_dir=self.tmp / "artifacts",
                        invocation_id=f"environment-rpc-{code}",
                        timeout_s=None,
                    )

                self.assertEqual(outcome["status"], "unknown")
                self.assertEqual(outcome["reason"],
                                 "environment-rpc-not-admitted")
                self.assertEqual(outcome["diagnostics"], diagnostics)
                self.assertFalse(outcome["diagnostics"]["publication_completed"])
                self.assertTrue(Path(outcome["result_artifact"]).is_file())


class NativeSuiteTests(unittest.TestCase):
    @need_mncs
    def test_native_suites_pass(self) -> None:
        for module in ("time", "schedule", "trigger", "evaluation",
                       "reconcile", "projection"):
            with self.subTest(module=module):
                result = native.run_test_suite(
                    mncs=MNCS,
                    program=str(REPO / "native" / "mncs" / "automation" /
                                f"{module}.mncs"),
                    libraries=LIBRARIES, timeout_s=300)
                self.assertEqual(result.get("classification"), "passed",
                                 result)


if __name__ == "__main__":
    unittest.main()
