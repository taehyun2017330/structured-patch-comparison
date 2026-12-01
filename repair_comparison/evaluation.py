"""Frozen, post-generation E1/E2/E3 evaluation with retained partial evidence.

No issue semantics belong here: scenarios are separately hashed argv adapters.
The receipt format records valid assertions separately from environment errors.
Integrity/access gates are operational controls, not an adversarial OS sandbox.
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import string
import subprocess
import time
from typing import Callable

from repair_pipeline.common import tree_digest

COMPONENTS = ("E1", "E2", "E3")
FORBIDDEN_AUTHOR_PARTS = {"evaluator_only", "candidate_patches", "generated_tests", "raw_runs", "selections"}


class EvaluationError(ValueError):
    pass


def now():
    return datetime.now(timezone.utc).isoformat()


def digest(path):
    path = Path(path)
    return tree_digest(path) if path.is_dir() else hashlib.sha256(path.read_bytes()).hexdigest()


def canonical(value):
    return (json.dumps(value, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()


def write_new(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(canonical(value))


def _date(value):
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, AttributeError) as exc:
        raise EvaluationError("invalid_timestamp") from exc
    if parsed.tzinfo is None:
        raise EvaluationError("timestamp_requires_timezone")
    return parsed


def _hash(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def author_access_gate(requested_paths, allowed_sources, denied_roots=()):
    """Allow exact frozen public files only; never resolve an arbitrary context path."""
    allowed = {str(Path(row["path"]).resolve()): row["sha256"] for row in allowed_sources}
    denied = [Path(p).resolve() for p in denied_roots]
    receipts = []
    for supplied in requested_paths:
        path = Path(supplied).resolve()
        if any(part in FORBIDDEN_AUTHOR_PARTS for part in path.parts):
            raise EvaluationError("author_forbidden_source")
        if any(path == root or path.is_relative_to(root) for root in denied):
            raise EvaluationError("author_denied_root")
        if str(path) not in allowed or digest(path) != allowed[str(path)]:
            raise EvaluationError("author_source_not_allowlisted_or_changed")
        receipts.append({"path": str(path), "sha256": allowed[str(path)]})
    return receipts


def _validate_definition(definition):
    if definition.get("schema_version") != 1:
        raise EvaluationError("unsupported_evaluation_schema")
    if definition.get("author", {}).get("producer_type") not in {"session_agent", "model", "human", "script"}:
        raise EvaluationError("missing_honest_author_provenance")
    if definition["author"]["producer_type"] == "model" and not definition["author"].get("recorded_request_id"):
        raise EvaluationError("model_author_requires_recorded_request")
    seen = set()
    for case in definition.get("cases", []):
        if not case.get("issue_id") or case["issue_id"] in seen:
            raise EvaluationError("invalid_or_duplicate_case")
        seen.add(case["issue_id"])
        if set(case.get("required_components", [])) != set(COMPONENTS):
            raise EvaluationError("all_three_components_must_be_required")
        ids = set()
        for scenario in case.get("scenarios", []):
            sid = scenario.get("scenario_id")
            if not sid or sid in ids or scenario.get("component") not in COMPONENTS:
                raise EvaluationError("invalid_or_duplicate_scenario")
            ids.add(sid)
            if scenario.get("expected_original") not in {"pass", "fail"}:
                raise EvaluationError("original_control_expectation_required")
            if scenario.get("kind") not in {"issue_reproduction", "preservation"}:
                raise EvaluationError("scenario_kind_required")
            if scenario["kind"] == "issue_reproduction" and scenario["expected_original"] != "fail":
                raise EvaluationError("reproduction_requires_failing_original")
            if not scenario.get("evidence") or not scenario.get("property"):
                raise EvaluationError("scenario_evidence_and_property_required")
            command = scenario.get("command")
            if not isinstance(command, list) or not command or any(not isinstance(s, str) or not s for s in command):
                raise EvaluationError("scenario_argv_required")
            for arg in command:
                try:
                    fields = list(string.Formatter().parse(arg))
                except ValueError as exc:
                    raise EvaluationError("invalid_command_placeholder") from exc
                if any(field is not None and (field not in {"python", "checkout", "scenario_dir"} or spec or conv)
                       for _, field, spec, conv in fields):
                    raise EvaluationError("invalid_command_placeholder")
            if type(scenario.get("repeats", 2)) is not int or not 1 <= scenario.get("repeats", 2) <= 5:
                raise EvaluationError("invalid_repeats")
            if not 0 < scenario.get("timeout_seconds", 30) <= 300:
                raise EvaluationError("invalid_timeout")
    if not seen:
        raise EvaluationError("empty_evaluation_manifest")


def seal_evaluation_manifest(definition, output_path):
    """Freeze definitions before generation. Does not read or execute candidates."""
    definition = copy.deepcopy(definition)
    _validate_definition(definition)
    source_rows = definition.get("allowed_sources", [])
    if not source_rows:
        raise EvaluationError("public_source_allowlist_required")
    author_access_gate([row["path"] for row in source_rows], source_rows,
                       definition.get("author_denied_roots", []))
    fixtures = definition.get("fixture_files", [])
    if not fixtures:
        raise EvaluationError("fixture_files_required")
    for row in source_rows + fixtures:
        if not _hash(row.get("sha256")) or digest(row["path"]) != row["sha256"]:
            raise EvaluationError("frozen_file_hash_mismatch")
    fixture_paths = {str(Path(row["path"]).resolve()) for row in fixtures}
    for case in definition["cases"]:
        for scenario in case["scenarios"]:
            directory = Path(scenario["scenario_dir"]).resolve()
            for arg in scenario["command"]:
                if "{scenario_dir}" in arg:
                    path = arg.format(scenario_dir=str(directory), python="PYTHON", checkout="CHECKOUT")
                    if str(Path(path).resolve()) not in fixture_paths:
                        raise EvaluationError("scenario_driver_not_frozen")
    definition["evaluation_suite_frozen_at"] = now()
    definition["integrity_scope"] = "hash and manifest gates; no proof of semantic validity or OS isolation"
    definition["evaluator_implementation_sha256"] = digest(Path(__file__))
    definition["execution_implementation"] = [{"path": str(path.resolve()), "sha256": digest(path)}
        for path in (Path(__file__), Path(__file__).with_name("isolation.py")) if path.exists()]
    write_new(output_path, definition)
    return {"path": str(Path(output_path).resolve()), "sha256": digest(output_path),
            "evaluation_suite_frozen_at": definition["evaluation_suite_frozen_at"]}


def validate_closure(manifest, closure):
    """All planned generation runs must end; completed runs bind selection bytes."""
    frozen = _date(manifest["evaluation_suite_frozen_at"])
    planned = closure.get("planned_run_ids")
    rows = closure.get("runs", [])
    if not isinstance(planned, list) or not planned or len(set(planned)) != len(planned):
        raise EvaluationError("planned_run_manifest_required")
    if {row.get("run_id") for row in rows} != set(planned) or len(rows) != len(planned):
        raise EvaluationError("generation_closure_missing_or_duplicate_runs")
    for row in rows:
        started = _date(row["generation_started_at"])
        ended = _date(row["generation_completed_at"])
        if started < frozen or ended < started:
            raise EvaluationError("evaluation_freeze_order_violation")
        if row.get("status") == "blocked":
            if not row.get("blocker"):
                raise EvaluationError("blocked_run_requires_reason")
        elif row.get("status") == "selected":
            if _date(row["selection_frozen_at"]) < ended:
                raise EvaluationError("selection_precedes_generation_end")
            if not _hash(row.get("selection_sha256")) or digest(row["selection_path"]) != row["selection_sha256"]:
                raise EvaluationError("selection_lock_mismatch")
        else:
            raise EvaluationError("generation_run_not_closed")
    return rows


def _run(scenario, target, location, python, directory):
    directory = Path(directory).resolve()
    directory.mkdir(parents=True)
    command = [arg.format(python=python, checkout=location, scenario_dir=scenario["scenario_dir"])
               for arg in scenario["command"]]
    stdout, stderr = directory / "stdout.log", directory / "stderr.log"
    from .isolation import command as isolated_command, profile, runtime_paths, safe_env
    env = safe_env(directory)
    requested_command = list(command)
    policy_path = directory / "execution.sb"
    boundary_error = None
    try:
        explicit = []
        for arg in command:
            value = arg.split("=", 1)[-1] if arg.startswith("-") and "=" in arg else arg
            if Path(value).is_absolute() and Path(value).is_file():
                explicit.append(value)
        policy_path.write_text(profile(runtime_paths(python) + [location, scenario["scenario_dir"], directory, *explicit],
                                       write_paths=[directory], network="loopback"))
        command = isolated_command(policy_path, command)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        boundary_error = "isolation_unavailable:" + type(exc).__name__
    started = now()
    start = time.monotonic()
    reason, code, receipt = "completed", None, None
    maximum = 1024 * 1024
    with stdout.open("wb") as out, stderr.open("wb") as err:
        try:
            if boundary_error:
                raise OSError(boundary_error)
            process = subprocess.Popen(command, cwd=location, env=env, stdin=subprocess.DEVNULL,
                                       stdout=out, stderr=err, start_new_session=True)
            try:
                while process.poll() is None:
                    if time.monotonic() - start >= scenario.get("timeout_seconds", 30):
                        reason = "timeout"
                        break
                    if max(stdout.stat().st_size, stderr.stat().st_size) > maximum:
                        reason = "output_limit"
                        break
                    try:
                        process.wait(timeout=0.05)
                    except subprocess.TimeoutExpired:
                        pass
            finally:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait()
                code = process.returncode
        except OSError as exc:
            reason = "process_start_error:" + type(exc).__name__
    size = {p.name: p.stat().st_size for p in (stdout, stderr)}
    if max(size.values()) > maximum:
        reason = "output_limit"
        for path in (stdout, stderr):
            with path.open("r+b") as stream:
                stream.truncate(min(maximum, path.stat().st_size))
    if reason == "completed":
        try:
            receipt = json.loads(stdout.read_text(errors="replace").strip().splitlines()[-1])
        except (ValueError, IndexError):
            reason = "missing_or_malformed_receipt"
    row = {"producer_type": "script", "target": target, "command": command,
           "requested_command": requested_command, "network_policy": "loopback",
           "isolation_backend": "macos-seatbelt-deny-default",
           "sandbox_profile_sha256": digest(policy_path) if policy_path.exists() else None,
           "started_at": started, "ended_at": now(), "exit_code": code, "receipt": receipt,
           "reason": reason, "stdout": str(stdout), "stderr": str(stderr),
           "stdout_sha256": digest(stdout), "stderr_sha256": digest(stderr),
           "observed_output_bytes": size, "capture_scope": "stdout/stderr up to 1 MiB each"}
    write_new(directory / "process.json", row)
    return row


def classify_receipt(row):
    """Failure evidence survives another assertion's error; completion stays false."""
    receipt = row.get("receipt")
    if row.get("reason") != "completed" or not isinstance(receipt, dict):
        return {"status": "incomplete", "complete": False, "valid_counterexamples": [],
                "unresolved": [row.get("reason", "missing_receipt")]}
    checks = receipt.get("checks")
    if (not isinstance(checks, list) or not checks or any(not isinstance(r, dict) or not isinstance(r.get("check_id"), str) for r in checks)
            or len({r.get("check_id") for r in checks}) != len(checks)):
        return {"status": "incomplete", "complete": False, "valid_counterexamples": [], "unresolved": ["invalid_check_list"]}
    bad = [r for r in checks if not r.get("check_id") or r.get("status") not in {"pass", "fail", "unknown"}
           or (r.get("status") in {"pass", "fail"} and (not r.get("assertion_evaluated") or not r.get("observation_recorded")))]
    if bad:
        return {"status": "incomplete", "complete": False, "valid_counterexamples": [], "unresolved": ["invalid_check_receipt"]}
    failures = [r["check_id"] for r in checks if r["status"] == "fail"]
    unknown = [r["check_id"] for r in checks if r["status"] == "unknown"]
    expected_exit = 2 if unknown else 1 if failures else 0
    if row.get("exit_code") != expected_exit:
        return {"status": "incomplete", "complete": False, "valid_counterexamples": [], "unresolved": ["receipt_exit_status_mismatch"]}
    return {"status": "failure" if failures else "incomplete" if unknown else "success",
            "complete": not unknown, "valid_counterexamples": failures, "unresolved": unknown,
            "check_ids": sorted(r["check_id"] for r in checks)}


def collapse_repeats(rows):
    values = [classify_receipt(row) for row in rows]
    if not values:
        return {"status": "incomplete", "complete": False, "valid_counterexamples": [], "unresolved": ["not_executed"]}
    same = all(value == values[0] for value in values)
    if not same:
        return {"status": "incomplete", "complete": False, "valid_counterexamples": [],
                "unresolved": ["unstable_repeats"], "raw_repeat_outcomes": values}
    return values[0]


def aggregate_components(scenarios):
    components = {}
    for component in COMPONENTS:
        rows = [r for r in scenarios if r["component"] == component]
        complete = bool(rows) and all(r["outcome"]["complete"] for r in rows)
        failures = [r["scenario_id"] + ":" + f for r in rows for f in r["outcome"]["valid_counterexamples"]]
        unresolved = [r["scenario_id"] + ":" + u for r in rows for u in r["outcome"]["unresolved"]]
        if not rows:
            unresolved.append("component_not_defined")
        components[component] = {"status": "failure" if failures else "success" if complete else "incomplete",
                                 "complete": complete, "valid_counterexamples": failures,
                                 "unresolved": unresolved, "scenario_ids": [r["scenario_id"] for r in rows]}
    complete = all(c["complete"] for c in components.values())
    status = "failure" if any(c["status"] == "failure" for c in components.values()) else "success" if complete else "incomplete"
    return {"status": status, "complete": complete, "components": components}


def evaluate(manifest_path, closure_path, output, executor: Callable | None = None):
    """Run only after every generation arm is closed. Evaluate every pool member.

    closure.case_targets provides original/reference/candidates, each with path,
    sha256 and python. No selected candidate is used to choose what to evaluate.
    Missing controls or components remain explicit incomplete records.
    """
    manifest_path, closure_path, output = map(Path, (manifest_path, closure_path, output))
    manifest, closure = json.loads(manifest_path.read_text()), json.loads(closure_path.read_text())
    _validate_definition(manifest)
    if closure.get("evaluation_manifest_sha256") != digest(manifest_path):
        raise EvaluationError("evaluation_manifest_lock_mismatch")
    validate_closure(manifest, closure)
    for row in manifest["allowed_sources"] + manifest["fixture_files"] + manifest.get("execution_implementation", []):
        if digest(row["path"]) != row["sha256"]:
            raise EvaluationError("frozen_file_changed")
    targets_by_case = closure.get("case_targets", {})
    for case in manifest["cases"]:
        targets = targets_by_case.get(case["issue_id"], {})
        candidates = targets.get("candidates", {})
        if not candidates or any(k in {"original", "reference"} for k in candidates):
            raise EvaluationError("all_candidate_targets_required")
        if set(candidates) != set(targets.get("candidate_ids", [])):
            raise EvaluationError("candidate_pool_coverage_mismatch")
        for row in [targets.get("original"), targets.get("reference")] + list(candidates.values()):
            if row is not None and (not _hash(row.get("sha256")) or digest(row["path"]) != row["sha256"]):
                raise EvaluationError("target_source_hash_mismatch")
    if output.exists():
        raise EvaluationError("evaluation_output_already_exists")
    output.mkdir(parents=True)
    runner = executor or _run
    results, raw = [], []
    count = 0
    process_ceiling = closure.get("max_processes")
    if type(process_ceiling) is not int or process_ceiling < 0:
        raise EvaluationError("evaluation_process_cap_required")
    for case in manifest["cases"]:
        issue_id = case["issue_id"]
        targets = targets_by_case[issue_id]
        all_targets = {"original": targets.get("original"), "reference": targets.get("reference"), **targets["candidates"]}
        by_candidate = {candidate: [] for candidate in targets["candidates"]}
        for scenario in case["scenarios"]:
            outcomes, executions = {}, {}
            for target, spec in all_targets.items():
                rows = []
                if spec is not None:
                    for repeat in range(scenario.get("repeats", 2)):
                        if count >= process_ceiling:
                            break
                        count += 1
                        before = digest(spec["path"])
                        row = runner(scenario, target, spec["path"], spec["python"], output / "runs" / f"{count:05d}")
                        row.update(issue_id=issue_id, scenario_id=scenario["scenario_id"], repeat=repeat + 1)
                        if digest(spec["path"]) != before or before != spec["sha256"]:
                            row["reason"] = "target_changed_during_execution"
                        if any(digest(f["path"]) != f["sha256"] for f in manifest["fixture_files"]):
                            row["reason"] = "evaluation_fixture_changed"
                        rows.append(row)
                        raw.append(row)
                outcome = collapse_repeats(rows)
                if len(rows) != scenario.get("repeats", 2):
                    outcome = {"status": "incomplete", "complete": False, "valid_counterexamples": [],
                               "unresolved": ["missing_control" if spec is None else "process_budget_exhausted"]}
                outcomes[target], executions[target] = outcome, rows
            expected = {"pass": "success", "fail": "failure"}[scenario["expected_original"]]
            valid = (outcomes["original"]["status"] == expected and
                     (outcomes["original"]["complete"] or (expected == "failure" and bool(outcomes["original"]["valid_counterexamples"]))) and
                     outcomes["reference"]["complete"] and outcomes["reference"]["status"] == "success" and
                     outcomes["original"].get("check_ids") == outcomes["reference"].get("check_ids"))
            for candidate in by_candidate:
                outcome = copy.deepcopy(outcomes[candidate])
                if not valid:
                    outcome = {"status": "incomplete", "complete": False, "valid_counterexamples": [], "unresolved": ["invalid_original_or_reference_control"]}
                elif outcome.get("check_ids") != outcomes["reference"].get("check_ids"):
                    outcome = {"status": "incomplete", "complete": False, "valid_counterexamples": [], "unresolved": ["check_collection_differs_from_control"]}
                by_candidate[candidate].append({"scenario_id": scenario["scenario_id"], "component": scenario["component"],
                    "controls_valid": valid, "controls": {k: outcomes[k] for k in ("original", "reference")},
                    "outcome": outcome, "raw_outcome": outcomes[candidate]})
        for candidate, scenarios in by_candidate.items():
            row = {"record_type": "independent_evaluation", "id": issue_id + ":evaluation:" + candidate, "producer": "script", "producer_type": "script", "timestamp": now(), "issue_id": issue_id,
                   "candidate_id": candidate, "evaluation_suite_frozen_at": manifest["evaluation_suite_frozen_at"],
                   "evaluated_at": now(), "evaluation_manifest_sha256": digest(manifest_path),
                   "author": manifest["author"], "run_ids": [r["run_id"] for r in closure["runs"] if r.get("issue_id") == issue_id], "scenarios": scenarios, **aggregate_components(scenarios)}
            results.append(row)
    (output / "independent_evaluation.jsonl").write_text("".join(json.dumps(row, sort_keys=True) + "\n" for row in results))
    (output / "evaluation_raw_runs.jsonl").write_text("".join(json.dumps(row, sort_keys=True) + "\n" for row in raw))
    report = {"schema_version": 1, "processes_executed": count, "max_processes": process_ceiling,
              "complete": all(row["complete"] for row in results), "candidate_records": len(results),
              "closure_sha256": digest(closure_path), "evaluation_manifest_sha256": digest(manifest_path)}
    write_new(output / "evaluation_report.json", report)
    return report


def validate_controls(manifest_path, controls_path, output, executor: Callable | None = None):
    """Run frozen original/reference scenarios before generation; never candidates.

    A controls plan has evaluation_manifest_sha256, max_processes, and case_targets
    containing exactly original/reference. This operation has no selection inputs.
    """
    manifest_path, controls_path, output = map(Path, (manifest_path, controls_path, output))
    manifest, plan = json.loads(manifest_path.read_text()), json.loads(controls_path.read_text())
    _validate_definition(manifest)
    if plan.get("evaluation_manifest_sha256") != digest(manifest_path):
        raise EvaluationError("evaluation_manifest_lock_mismatch")
    for row in manifest["allowed_sources"] + manifest["fixture_files"] + manifest.get("execution_implementation", []):
        if digest(row["path"]) != row["sha256"]:
            raise EvaluationError("frozen_file_changed")
    maximum = plan.get("max_processes")
    if type(maximum) is not int or maximum < 0:
        raise EvaluationError("evaluation_process_cap_required")
    for case in manifest["cases"]:
        targets = plan.get("case_targets", {}).get(case["issue_id"], {})
        if set(targets) != {"original", "reference"}:
            raise EvaluationError("controls_only_requires_original_and_reference")
        for row in targets.values():
            if not _hash(row.get("sha256")) or digest(row["path"]) != row["sha256"]:
                raise EvaluationError("control_source_hash_mismatch")
    if output.exists():
        raise EvaluationError("evaluation_output_already_exists")
    output.mkdir(parents=True)
    runner, raw, controls, count = executor or _run, [], [], 0
    for case in manifest["cases"]:
        for scenario in case["scenarios"]:
            outcomes = {}
            for target, spec in plan["case_targets"][case["issue_id"]].items():
                rows = []
                for repeat in range(scenario.get("repeats", 2)):
                    if count >= maximum:
                        break
                    count += 1
                    if digest(spec["path"]) != spec["sha256"]:
                        raise EvaluationError("control_changed_before_execution")
                    row = runner(scenario, target, spec["path"], spec["python"], output / "runs" / f"{count:05d}")
                    row.update(issue_id=case["issue_id"], scenario_id=scenario["scenario_id"], repeat=repeat + 1)
                    if digest(spec["path"]) != spec["sha256"]:
                        row["reason"] = "control_changed_during_execution"
                    if any(digest(f["path"]) != f["sha256"] for f in manifest["fixture_files"]):
                        row["reason"] = "evaluation_fixture_changed"
                    rows.append(row)
                    raw.append(row)
                result = collapse_repeats(rows)
                if len(rows) != scenario.get("repeats", 2):
                    result = {"status": "incomplete", "complete": False, "valid_counterexamples": [], "unresolved": ["process_budget_exhausted"]}
                outcomes[target] = result
            expected = {"pass": "success", "fail": "failure"}[scenario["expected_original"]]
            valid = (outcomes["original"]["status"] == expected and
                     (outcomes["original"]["complete"] or (expected == "failure" and bool(outcomes["original"]["valid_counterexamples"]))) and
                     outcomes["reference"]["complete"] and outcomes["reference"]["status"] == "success" and
                     outcomes["original"].get("check_ids") == outcomes["reference"].get("check_ids"))
            controls.append({"record_type": "evaluation_control", "id": scenario["scenario_id"] + ":controls",
                "producer": "script", "timestamp": now(), "issue_id": case["issue_id"],
                "scenario_id": scenario["scenario_id"], "component": scenario["component"], "controls_valid": valid,
                "expected_original": scenario["expected_original"], "outcomes": outcomes,
                "evaluation_suite_frozen_at": manifest["evaluation_suite_frozen_at"]})
    (output / "control_results.jsonl").write_text("".join(json.dumps(row, sort_keys=True) + "\n" for row in controls))
    (output / "control_raw_runs.jsonl").write_text("".join(json.dumps(row, sort_keys=True) + "\n" for row in raw))
    missing = [{"issue_id": case["issue_id"], "component": component} for case in manifest["cases"] for component in COMPONENTS
               if not any(s["component"] == component for s in case["scenarios"])]
    report = {"record_type": "control_validation", "producer": "script", "timestamp": now(),
              "controls_valid": all(row["controls_valid"] for row in controls) and not missing,
              "scenario_controls_valid": sum(row["controls_valid"] for row in controls), "scenario_count": len(controls),
              "missing_components": missing, "processes_executed": count, "max_processes": maximum,
              "evaluation_manifest_sha256": digest(manifest_path), "controls_plan_sha256": digest(controls_path),
              "candidate_execution": "none"}
    write_new(output / "control_validation.json", report)
    return report
