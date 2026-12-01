"""Run a frozen independent test adapter after selection, without shell commands.

The adapter's final stdout line must be a JSON receipt containing
evaluation_status, tests_executed, failures, errors and skipped. Exit codes alone
cannot distinguish a failed assertion from a broken test environment. A receipt
is an adapter contract, not a proof of semantic correctness or a security sandbox.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import string
import subprocess
import time
from typing import Any


class EvaluationError(ValueError):
    """The frozen selection or execution plan is unsafe or inconsistent."""


def _json_bytes(value: Any) -> bytes:
    return (json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n").encode()


def _hash(value: Any) -> str:
    return hashlib.sha256(_json_bytes(value)).hexdigest()


def _file_hash(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(block)
    return hasher.hexdigest()


def _write(path: Path, value: Any) -> None:
    path.write_bytes(_json_bytes(value))


def _command_files(plan: dict) -> dict[str, str]:
    """Fingerprint directly named driver/executable files outside locked inputs."""
    protected = [Path(plan["evaluation_dir"])] + [Path(path) for path in plan["checkouts"].values()]
    files = {}
    for argument in plan["command"]:
        # Candidate/fixture paths have their own complete tree digests.
        if "{checkout}" in argument or "{evaluation_dir}" in argument:
            continue
        rendered = argument.format(python=plan["python"])
        path = Path(rendered)
        try:
            if not path.is_absolute() or not path.is_file():
                continue
            path = path.resolve()
            if not any(path.is_relative_to(root) for root in protected):
                files[str(path)] = _file_hash(path)
        except OSError:
            continue
    return files


def _digest(path: Path) -> str:
    # Shared with the gate/selection lock; no evaluation data flows upstream.
    from repair_pipeline.common import tree_digest

    return tree_digest(path)


def _valid_hash(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _positive_number(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def _validate(selection: dict, plan: dict) -> dict:
    if not isinstance(selection, dict) or not isinstance(plan, dict):
        raise EvaluationError("selection_and_plan_must_be_objects")
    order = selection.get("candidate_order")
    if (not isinstance(order, list) or not order or
            any(not isinstance(x, str) or not x or x in {"base", "reference"} for x in order) or
            len(set(order)) != len(order)):
        raise EvaluationError("invalid_candidate_order")
    for field in ("selected", "recommendation"):
        if field not in selection or selection[field] is not None and selection[field] not in order:
            raise EvaluationError("invalid_" + field)
    command = plan.get("command")
    if not isinstance(command, list) or not command or any(not isinstance(x, str) or not x for x in command):
        raise EvaluationError("command_must_be_nonempty_argv")
    for argument in command:
        try:
            fields = list(string.Formatter().parse(argument))
        except ValueError as exc:
            raise EvaluationError("malformed_command_placeholder") from exc
        if any(field is not None and (field not in {"python", "checkout", "evaluation_dir"}
                                      or spec or conversion)
               for _, field, spec, conversion in fields):
            raise EvaluationError("unsupported_command_placeholder")
    timeout = plan.get("timeout_seconds", 60)
    repeats = plan.get("repeats", 2)
    max_output = plan.get("max_output_bytes", 1024 * 1024)
    if not _positive_number(timeout) or type(repeats) is not int or not 1 <= repeats <= 100:
        raise EvaluationError("invalid_process_budget")
    if type(max_output) is not int or max_output <= 0:
        raise EvaluationError("invalid_output_byte_ceiling")
    if plan.get("result_protocol", "json-receipt-v1") != "json-receipt-v1":
        raise EvaluationError("unsupported_result_protocol")
    reference_required = plan.get("require_reference_control", True)
    if type(reference_required) is not bool:
        raise EvaluationError("require_reference_control_must_be_boolean")
    expected_base = plan.get("expected_base", "fail")
    if expected_base not in {"pass", "fail"}:
        raise EvaluationError("invalid_expected_base")
    pass_codes = plan.get("pass_exit_codes", [0])
    fail_codes = plan.get("failure_exit_codes", [1])
    if (any(not isinstance(codes, list) or not codes or
            any(type(code) is not int or not 0 <= code <= 255 for code in codes)
            or len(set(codes)) != len(codes) for codes in (pass_codes, fail_codes)) or
            set(pass_codes) & set(fail_codes)):
        raise EvaluationError("invalid_exit_codes")
    expected_tests = plan.get("expected_tests")
    if expected_tests is not None and (type(expected_tests) is not int or expected_tests <= 0):
        raise EvaluationError("invalid_expected_tests")
    checkouts = plan.get("checkouts")
    if not isinstance(checkouts, dict):
        raise EvaluationError("missing_checkouts")
    required = ["base"] + order
    if reference_required or "reference" in checkouts:
        required.insert(1, "reference")
    if any(not isinstance(checkouts.get(key), str) for key in required):
        raise EvaluationError("missing_candidate_or_control_checkout")
    maximum = plan.get("max_processes", len(required) * repeats)
    if type(maximum) is not int or maximum < len(required) * repeats:
        raise EvaluationError("process_budget_exceeded")
    bound = selection.get("checkout_sha256")
    if not isinstance(bound, dict) or any(not _valid_hash(bound.get(key)) for key in ["base"] + order):
        raise EvaluationError("missing_locked_checkout_hash")
    if "reference" in required and not _valid_hash(plan.get("reference_sha256")):
        raise EvaluationError("missing_reference_sha256")
    evaluation_dir = Path(plan.get("evaluation_dir", "")).resolve()
    if not plan.get("evaluation_dir") or not evaluation_dir.is_dir():
        raise EvaluationError("missing_evaluation_directory")
    python = plan.get("python")
    if not isinstance(python, str) or not python or not Path(python).is_file():
        raise EvaluationError("python_must_name_existing_executable")
    for key in required:
        checkout = Path(checkouts[key]).resolve()
        if not checkout.is_dir():
            raise EvaluationError("missing_checkout:" + key)
        if checkout == evaluation_dir or evaluation_dir.is_relative_to(checkout):
            raise EvaluationError("evaluation_directory_inside_checkout")
    checkout_roots = [Path(checkouts[key]).resolve() for key in required]
    for argument in command:
        # Literal paths would bypass the frozen fixture snapshot or bind every
        # invocation to one checkout. Check both argv paths and --option=/path.
        if any("{" + name + "}" in argument for name in ("python", "checkout", "evaluation_dir")):
            continue
        literal = argument.split("=", 1)[1] if argument.startswith("-") and "=" in argument else argument
        path = Path(literal)
        if not path.is_absolute():
            continue
        resolved = path.resolve()
        if resolved == evaluation_dir or resolved.is_relative_to(evaluation_dir):
            raise EvaluationError("literal_evaluation_path_requires_evaluation_dir_placeholder")
        if any(resolved == root or resolved.is_relative_to(root) for root in checkout_roots):
            raise EvaluationError("literal_checkout_path_requires_checkout_placeholder")
    return dict(plan, command=command, python=str(Path(python).resolve()),
                evaluation_dir=str(evaluation_dir), timeout_seconds=timeout, repeats=repeats,
                max_output_bytes=max_output,
                require_reference_control=reference_required, expected_base=expected_base,
                pass_exit_codes=pass_codes, failure_exit_codes=fail_codes,
                max_processes=maximum,
                result_protocol="json-receipt-v1", expected_tests=expected_tests,
                checkouts={key: str(Path(checkouts[key]).resolve()) for key in required})


def _receipt(stdout: Path, exit_code: int | None, plan: dict) -> tuple[str, str, dict | None]:
    # Read only a tail: raw output remains on disk and cannot exhaust model memory.
    with stdout.open("rb") as stream:
        stream.seek(max(0, stdout.stat().st_size - 65536))
        lines = stream.read().decode("utf-8", errors="replace").splitlines()
    lines = [line for line in lines if line.strip()]
    try:
        receipt = json.loads(lines[-1]) if lines else None
    except (ValueError, IndexError):
        return "unknown", "missing_or_malformed_receipt", None
    if not isinstance(receipt, dict):
        return "unknown", "missing_or_malformed_receipt", None
    counts = [receipt.get(key) for key in ("tests_executed", "failures", "errors", "skipped")]
    if any(type(value) is not int or value < 0 for value in counts) or counts[0] == 0:
        return "unknown", "invalid_or_empty_test_counts", receipt
    tests, failures, errors, skipped = counts
    if failures + errors + skipped > tests:
        return "unknown", "inconsistent_test_counts", receipt
    if plan["expected_tests"] is not None and tests != plan["expected_tests"]:
        return "unknown", "unexpected_test_count", receipt
    if errors or skipped or receipt.get("evaluation_status") == "error":
        return "unknown", "test_errors_or_skips", receipt
    status = receipt.get("evaluation_status")
    if status == "pass" and not failures and exit_code in plan["pass_exit_codes"]:
        return "pass", "completed_assertions", receipt
    if status == "fail" and failures > 0 and exit_code in plan["failure_exit_codes"]:
        return "fail", "completed_assertions", receipt
    return "unknown", "receipt_exit_status_mismatch", receipt


def _run(target: str, checkout: Path, evaluation_dir: Path, plan: dict,
         output: Path, index: int) -> dict:
    directory = output / "runs" / f"{index:04d}"
    directory.mkdir(parents=True)
    stdout, stderr = directory / "stdout.log", directory / "stderr.log"
    arguments = [arg.format(python=plan["python"], checkout=str(checkout),
                            evaluation_dir=str(evaluation_dir)) for arg in plan["command"]]
    env = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "WINDIR", "LANG", "LC_ALL")
           if key in os.environ}
    env.update(PYTHONHASHSEED="0", PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1")
    started = time.monotonic()
    code, reason, status, receipt = None, "process_start_error", "unknown", None
    error = None
    with stdout.open("wb") as out, stderr.open("wb") as err:
        try:
            process = subprocess.Popen(arguments, cwd=checkout, env=env, stdin=subprocess.DEVNULL,
                                       stdout=out, stderr=err, shell=False,
                                       start_new_session=os.name == "posix")
            try:
                while True:
                    if any(path.stat().st_size > plan["max_output_bytes"] for path in (stdout, stderr)):
                        reason = "output_limit"
                        break
                    remaining = plan["timeout_seconds"] - (time.monotonic() - started)
                    if remaining <= 0:
                        reason = "timeout"
                        break
                    try:
                        code = process.wait(timeout=min(remaining, 0.05))
                        reason = "completed"
                        break
                    except subprocess.TimeoutExpired:
                        continue
            finally:
                # Descendants must not outlive the bounded adapter invocation.
                if os.name == "posix":
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                elif process.poll() is None:
                    process.kill()
                process.wait()
                code = process.returncode
        except OSError as exc:
            error = f"{type(exc).__name__}: {exc}"
    observed_bytes = {path.name: path.stat().st_size for path in (stdout, stderr)}
    truncated = any(size > plan["max_output_bytes"] for size in observed_bytes.values())
    if truncated:
        reason = "output_limit"
        for path in (stdout, stderr):
            with path.open("r+b") as stream:
                stream.truncate(min(observed_bytes[path.name], plan["max_output_bytes"]))
    if reason == "completed":
        status, reason, receipt = _receipt(stdout, code, plan)
    result = {"target": target, "command": arguments, "cwd": str(checkout),
              "status": status, "reason": reason, "exit_code": code,
              "elapsed_seconds": round(time.monotonic() - started, 6),
              "timeout_seconds": plan["timeout_seconds"], "receipt": receipt,
              "max_output_bytes": plan["max_output_bytes"], "observed_output_bytes": observed_bytes,
              "output_truncated": truncated,
              "stdout": str(stdout.relative_to(output)), "stderr": str(stderr.relative_to(output)),
              "stdout_sha256": _file_hash(stdout),
              "stderr_sha256": _file_hash(stderr), "error": error}
    _write(directory / "process.json", result)
    return result


def _collapse(runs: list[dict]) -> dict:
    statuses = {run["status"] for run in runs}
    status = next(iter(statuses)) if len(statuses) == 1 else "unknown"
    if status == "unknown":
        reason = "inconsistent_repeats" if len(statuses) > 1 else "inconclusive_process"
    elif len({run["receipt"]["tests_executed"] for run in runs}) != 1:
        status, reason = "unknown", "inconsistent_test_counts_across_repeats"
    else:
        reason = "stable_completed_assertions"
    return {"status": status, "reason": reason, "runs": runs}


def evaluate(selection_path: Path, plan: dict, output: Path) -> dict:
    """Evaluate a hash-locked selection in a new directory; never generate tests.

    Structural/integrity errors raise EvaluationError before execution. Runtime
    errors, timeouts, missing assertions and invalid controls remain unknown.
    The output directory must not exist; old evidence is never overwritten.
    """
    selection_path, output = Path(selection_path).resolve(), Path(output).resolve()
    if not isinstance(plan, dict):
        raise EvaluationError("plan_must_be_object")
    raw_selection = selection_path.read_bytes()
    selection_hash = hashlib.sha256(raw_selection).hexdigest()
    if not _valid_hash(plan.get("selection_sha256")) or plan["selection_sha256"] != selection_hash:
        raise EvaluationError("selection_sha256_mismatch")
    try:
        selection = json.loads(raw_selection)
    except ValueError as exc:
        raise EvaluationError("invalid_selection_json") from exc
    normalized = _validate(selection, plan)
    if output.exists():
        raise EvaluationError("evaluation_output_already_exists")
    evaluation_dir = Path(normalized["evaluation_dir"])
    protected = [evaluation_dir] + [Path(path) for path in normalized["checkouts"].values()]
    if any(output == path or output.is_relative_to(path) for path in protected):
        raise EvaluationError("output_inside_evaluation_input")
    locked_hashes = dict(selection["checkout_sha256"])
    if "reference" in normalized["checkouts"]:
        locked_hashes["reference"] = normalized["reference_sha256"]
    observed_hashes = {key: _digest(Path(path)) for key, path in normalized["checkouts"].items()}
    if any(observed_hashes[key] != locked_hashes[key] for key in observed_hashes):
        raise EvaluationError("checkout_sha256_mismatch")
    fixture_hash = _digest(evaluation_dir)
    if plan.get("evaluation_sha256") is not None and plan["evaluation_sha256"] != fixture_hash:
        raise EvaluationError("evaluation_sha256_mismatch")
    output.mkdir(parents=True)
    (output / "selection.json").write_bytes(raw_selection)
    _write(output / "plan.json", normalized)
    snapshot = output / "evaluation_fixture"
    shutil.copytree(evaluation_dir, snapshot, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".git", ".venv"))
    if _digest(snapshot) != fixture_hash:
        raise EvaluationError("evaluation_snapshot_sha256_mismatch")
    protocol = {key: normalized[key] for key in (
        "command", "python", "timeout_seconds", "repeats", "pass_exit_codes", "failure_exit_codes",
        "expected_base", "require_reference_control", "result_protocol", "expected_tests", "max_output_bytes")}
    protocol["evaluation_sha256"] = fixture_hash
    protocol["driver_files_sha256"] = _command_files(normalized)
    protocol["runner_sha256"] = _digest(Path(__file__).parent)
    results, integrity_errors, counter = {}, [], 0
    for target, location in normalized["checkouts"].items():
        runs = []
        for _ in range(normalized["repeats"]):
            if integrity_errors:
                break
            counter += 1
            run = _run(target, Path(location), snapshot, normalized, output, counter)
            runs.append(run)
            try:
                if _digest(Path(location)) != observed_hashes[target]:
                    integrity_errors.append("checkout_changed:" + target)
                if _digest(snapshot) != fixture_hash:
                    integrity_errors.append("evaluation_fixture_changed")
                for filename, expected in protocol["driver_files_sha256"].items():
                    if _file_hash(Path(filename)) != expected:
                        integrity_errors.append("evaluation_driver_changed:" + filename)
            except (OSError, ValueError) as exc:
                integrity_errors.append("input_integrity_error:" + type(exc).__name__)
            if integrity_errors:
                run["status"], run["reason"] = "unknown", "input_integrity_changed"
                _write(output / "runs" / f"{counter:04d}" / "process.json", run)
        results[target] = (_collapse(runs) if runs else
                           {"status": "unknown", "reason": "not_run_after_integrity_failure", "runs": []})
    try:
        selection_unchanged = _file_hash(selection_path) == selection_hash
    except OSError:
        selection_unchanged = False
    if not selection_unchanged:
        integrity_errors.append("selection_changed_during_evaluation")
    # A candidate cannot pass a smaller collected suite than its controls.
    control_counts = {
        run["receipt"]["tests_executed"] for key in ("base", "reference") if key in results
        for run in results[key]["runs"] if run["status"] in {"pass", "fail"}
    }
    if len(control_counts) > 1:
        integrity_errors.append("inconsistent_control_test_counts")
    elif len(control_counts) == 1:
        control_count = next(iter(control_counts))
        for target in selection["candidate_order"]:
            result = results[target]
            if result["status"] in {"pass", "fail"} and any(
                    run["receipt"]["tests_executed"] != control_count for run in result["runs"]):
                result["status"], result["reason"] = "unknown", "collection_count_differs_from_controls"
    controls_valid = not integrity_errors and results["base"]["status"] == normalized["expected_base"]
    if "reference" in results:
        controls_valid = controls_valid and results["reference"]["status"] == "pass"
    candidate_results = {key: results[key] for key in selection["candidate_order"]}

    def success(candidate: str | None) -> bool | None:
        if not controls_valid or candidate is None:
            return None
        status = candidate_results[candidate]["status"]
        return {"pass": True, "fail": False, "unknown": None}[status]

    statuses = [value["status"] for value in candidate_results.values()]
    pool_success = (True if "pass" in statuses else False if all(s == "fail" for s in statuses) else None)
    if not controls_valid:
        pool_success = None
    selected_success = success(selection["selected"])
    report = {
        "schema_version": 1, "stage": "independent_evaluation",
        "scope": "supplied independent suite only; no global semantic correctness claim",
        "case_id": selection.get("case_id"), "arm": selection.get("arm"),
        "selection_sha256": selection_hash, "selection_state": selection.get("state"),
        "selected": selection["selected"], "recommendation": selection["recommendation"],
        "candidate_order": selection["candidate_order"],
        "candidate_hashes": selection.get("candidate_hashes"),
        "comparability": selection.get("comparability"), "checkout_sha256": observed_hashes,
        "evaluation_sha256": fixture_hash, "evaluation_protocol_sha256": _hash(protocol),
        "evaluation_protocol": protocol, "controls_valid": controls_valid,
        "controls": {key: results[key] for key in ("base", "reference") if key in results},
        "candidate_results": candidate_results, "integrity_errors": sorted(set(integrity_errors)),
        "pool_contains_successful_candidate": pool_success, "selection_success": selected_success,
        "selection_success_given_pool_success": selected_success if pool_success is True else None,
        "recommendation_success": success(selection["recommendation"]),
        "processes_executed": counter,
        "processes_planned": len(normalized["checkouts"]) * normalized["repeats"],
        "max_processes": normalized["max_processes"],
    }
    _write(output / "evaluation.json", report)
    return report
