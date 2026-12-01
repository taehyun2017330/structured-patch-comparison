"""Bounded fresh-process execution and deterministic evidence aggregation."""
import hashlib
import json
import math
import os
from pathlib import Path
import re
import signal
import subprocess
import time


OUTCOMES = {"pass", "fail", "unknown"}


def validate_checks(checks):
    """Validate frozen, reviewed assertion declarations before any execution."""
    if not isinstance(checks, list) or not checks:
        raise ValueError("checks must be a nonempty list of reviewed declarations")
    seen = set()
    for check in checks:
        if not isinstance(check, dict):
            raise ValueError("check must be an object")
        if set(check) - {"id", "args", "kwargs", "expected", "expected_exception", "allow_exception_failure"}:
            raise ValueError("unrecognized check field")
        check_id = check.get("id")
        if not isinstance(check_id, str) or not check_id or check_id in seen:
            raise ValueError("check IDs must be nonempty and unique")
        seen.add(check_id)
        if not isinstance(check.get("args", []), list) or not isinstance(check.get("kwargs", {}), dict):
            raise ValueError("check args must be a list and kwargs an object")
        if any(not isinstance(key, str) for key in check.get("kwargs", {})):
            raise ValueError("kwargs keys must be strings")
        expected_exception = check.get("expected_exception")
        if expected_exception is None and "expected" not in check:
            raise ValueError("return assertions require expected")
        if expected_exception is not None:
            if "expected" in check:
                raise ValueError("expected and expected_exception are mutually exclusive")
            if isinstance(expected_exception, str):
                if not expected_exception:
                    raise ValueError("expected exception type is empty")
            elif isinstance(expected_exception, dict):
                if set(expected_exception) - {"type", "message"} or not isinstance(expected_exception.get("type"), str) or not expected_exception["type"]:
                    raise ValueError("invalid expected exception declaration")
                if "message" in expected_exception and not isinstance(expected_exception["message"], str):
                    raise ValueError("expected exception message must be a string")
            else:
                raise ValueError("expected_exception must be a type string or object")
        if type(check.get("allow_exception_failure", False)) is not bool:
            raise ValueError("allow_exception_failure must be boolean")
    # Round-trip rejects NaN, opaque objects, and non-JSON declarations. Keys are
    # checked recursively so JSON's implicit integer-key conversion cannot hide
    # a difference from the reviewed value.
    def json_value(value):
        if value is None or type(value) in (str, bool, int, float):
            return
        if type(value) is list:
            for item in value:
                json_value(item)
            return
        if type(value) is dict and all(type(key) is str for key in value):
            for item in value.values():
                json_value(item)
            return
        raise ValueError("checks must contain only literal JSON values")
    json_value(checks)
    try:
        json.dumps(checks, allow_nan=False)
    except (ValueError, TypeError) as error:
        raise ValueError("checks must contain only finite JSON values") from error
    return checks


def _write_json(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")


def _unknown(kind, **extra):
    return dict({"schema_version": 1, "status": "unknown", "kind": kind,
                 "observations": [], "trace": [], "reach": [], "guard_events": [],
                 "observation_audit": {"eligible": False}}, **extra)


def _fingerprint(record):
    payload = {key: record.get(key) for key in
               ("status", "kind", "observations", "trace", "reach", "guard_events", "observation_audit", "exception")}
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _stop_group(process):
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        if process.poll() is None:
            process.kill()


def _source_hashes(checkout, targets):
    result = {}
    for target in targets:
        path = (checkout / target["path"]).resolve()
        if checkout not in path.parents:
            raise ValueError("target path resolves outside checkout")
        result[target["path"]] = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
    return result


def _output_sizes(paths):
    return {path.name: path.stat().st_size if path.exists() else 0 for path in paths}


def _cap_outputs(paths, limit):
    """Retain at most limit bytes total across stdout, stderr, and raw result.

    An over-limit raw result may be a truncated byte prefix, not valid JSON;
    process.json always retains the collector's explicit unknown classification.
    """
    remaining = limit
    for path in paths:
        if not path.exists():
            path.touch()
        size = path.stat().st_size
        keep = min(size, remaining)
        if size > keep:
            with path.open("r+b") as handle:
                handle.truncate(keep)
        remaining -= keep
    return _output_sizes(paths)


def execute_test(test_code, targets_by_label, checkouts, python, output,
                 repeats=2, timeout_seconds=10, checks=None, max_output_bytes=1048576):
    """Execute frozen run_case() and reviewed check_call(id, callable) calls.

    Output must name a new directory. Every process has a manifest, raw result,
    stdout, stderr, and process record. Only equal eligible repeated observations
    become pass/fail; all harness, environment, guard, or stability errors are
    unknown. No network model or benchmark evaluator is used here.
    """
    if type(max_output_bytes) is not int or max_output_bytes <= 0:
        raise ValueError("max_output_bytes must be a positive integer")
    if not isinstance(test_code, str) or not test_code.strip():
        raise ValueError("test_code must be nonempty Python source")
    if type(repeats) is not int or repeats < 2:
        raise ValueError("at least two fresh processes per label are required")
    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)) or not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be positive")
    if not isinstance(checkouts, dict) or not isinstance(targets_by_label, dict) or not checkouts or set(checkouts) != set(targets_by_label):
        raise ValueError("checkouts and targets_by_label must have exactly the same nonempty labels")
    reviewed = validate_checks(checks)
    roots = {}
    for label, checkout in checkouts.items():
        if not isinstance(label, str) or not label:
            raise ValueError("labels must be nonempty strings")
        roots[label] = Path(checkout).resolve()
        if not roots[label].is_dir():
            raise ValueError("checkout does not exist")
        targets = targets_by_label[label]
        if not isinstance(targets, list) or not targets:
            raise ValueError("each label must declare at least one target")
        for target in targets:
            if not isinstance(target, dict) or not isinstance(target.get("path"), str) or not isinstance(target.get("qualified_name"), str):
                raise ValueError("target needs path and qualified_name")
            relative = Path(target["path"])
            if relative.is_absolute() or ".." in relative.parts:
                raise ValueError("target path must be checkout relative")
            if not isinstance(target.get("witness_lines", []), list) or any(type(line) is not int or line < 1 for line in target.get("witness_lines", [])):
                raise ValueError("witness_lines must be positive line numbers")
        _source_hashes(roots[label], targets)
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    source_path = output / "test.py"
    source_path.write_text(test_code, encoding="utf-8")
    _write_json(output / "reviewed-checks.json", reviewed)
    worker = Path(__file__).with_name("probe_worker.py").resolve()
    aggregate = {"schema_version": 1, "outcomes": {}, "completed": True, "process_count": 0,
                 "repeats": repeats, "max_output_bytes": max_output_bytes, "runs": {}, "diagnostics": {},
                 "test_sha256": hashlib.sha256(test_code.encode("utf-8")).hexdigest(),
                 "checks_sha256": hashlib.sha256(json.dumps(reviewed, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest(),
                 "sandbox": "operational_guards_not_adversarial_isolation"}
    for label_index, (label, checkout) in enumerate(roots.items()):
        slug = re.sub(r"[^a-zA-Z0-9_-]", "_", label)[:48]
        label_dir = output / ("%03d-%s" % (label_index, slug))
        label_dir.mkdir()
        records = []
        baseline_hashes = _source_hashes(checkout, targets_by_label[label])
        for repetition in range(repeats):
            run_dir = label_dir / ("repeat-%02d" % (repetition + 1))
            run_dir.mkdir()
            raw_path = run_dir / "raw-result.json"
            manifest_path = run_dir / "manifest.json"
            manifest = {"checkout": str(checkout), "test_path": str(source_path),
                        "targets": targets_by_label[label], "checks": reviewed,
                        "max_output_bytes": max_output_bytes}
            _write_json(manifest_path, manifest)
            env = dict(os.environ)
            env.pop("PYTHONPATH", None)
            env.pop("PYTHONHOME", None)
            env.update({"PYTHONDONTWRITEBYTECODE": "1", "PYTHONHASHSEED": "0", "PYTHONNOUSERSITE": "1"})
            command = [str(python), "-B", str(worker), "--manifest", str(manifest_path), "--output", str(raw_path)]
            start = time.monotonic()
            process = None
            stdout_path, stderr_path = run_dir / "stdout.log", run_dir / "stderr.log"
            captured_paths = (stdout_path, stderr_path, raw_path)
            timed_out = output_limited = False
            output_sizes = {}
            try:
                # Never buffer arbitrary candidate output in the orchestrator.
                with stdout_path.open("wb") as out, stderr_path.open("wb") as err:
                    process = subprocess.Popen(command, cwd=str(run_dir), env=env,
                                               stdout=out, stderr=err, stdin=subprocess.DEVNULL,
                                               start_new_session=True)
                    aggregate["process_count"] += 1
                    try:
                        while True:
                            output_sizes = _output_sizes(captured_paths)
                            if sum(output_sizes.values()) > max_output_bytes:
                                output_limited = True
                                break
                            if process.poll() is not None:
                                break
                            if time.monotonic() - start >= timeout_seconds:
                                timed_out = True
                                break
                            time.sleep(min(0.01, max(0.001, timeout_seconds - (time.monotonic() - start))))
                    finally:
                        _stop_group(process)
                        process.wait(timeout=5)
                # A short-lived noisy process can exit between polling ticks.
                output_sizes = _output_sizes(captured_paths)
                output_limited = output_limited or sum(output_sizes.values()) > max_output_bytes
                if output_limited:
                    record = _unknown("output_limit")
                    aggregate["completed"] = False
                elif timed_out:
                    record = _unknown("timeout")
                    aggregate["completed"] = False
                elif process.returncode != 0:
                    record = _unknown("worker_exit", returncode=process.returncode)
                    aggregate["completed"] = False
                elif not raw_path.is_file():
                    record = _unknown("missing_worker_result")
                    aggregate["completed"] = False
                else:
                    try:
                        record = json.loads(raw_path.read_text(encoding="utf-8"))
                        if not isinstance(record, dict) or record.get("status") not in OUTCOMES:
                            raise ValueError("invalid worker result")
                        if record["status"] != "unknown" and not record.get("observation_audit", {}).get("eligible"):
                            raise ValueError("worker outcome lacks observation audit")
                        _fingerprint(record)
                    except (OSError, ValueError, TypeError) as error:
                        record = _unknown("invalid_worker_result", error=str(error))
                        aggregate["completed"] = False
            except OSError as error:
                record = _unknown("worker_launch_error", error=str(error))
                aggregate["completed"] = False
            after_hashes = _source_hashes(checkout, targets_by_label[label])
            if after_hashes != baseline_hashes:
                record = _unknown("target_source_changed", worker_record=record)
            if not raw_path.exists():
                _write_json(raw_path, dict(record, result_origin="collector"))
            retained_sizes = _cap_outputs(captured_paths, max_output_bytes)
            process_record = {"label": label, "repetition": repetition + 1, "command": command,
                              "returncode": process.returncode if process else None,
                              "elapsed_seconds": time.monotonic() - start, "timed_out": timed_out,
                              "output_limited": output_limited or record["kind"] == "output_limit",
                              "output_bytes_observed": output_sizes, "output_bytes_retained": retained_sizes,
                              "max_output_bytes": max_output_bytes,
                              "source_hashes_before": baseline_hashes, "source_hashes_after": after_hashes,
                              "result": record, "directory": str(run_dir)}
            _write_json(run_dir / "process.json", process_record)
            records.append(process_record)
        equal = len({_fingerprint(item["result"]) for item in records}) == 1
        status = records[0]["result"]["status"] if equal else "unknown"
        aggregate["outcomes"][label] = status
        if status == "unknown":
            aggregate["completed"] = False
        aggregate["runs"][label] = records
        aggregate["diagnostics"][label] = {
            "stable": equal, "kind": records[0]["result"]["kind"] if equal else "unstable_repetitions",
            "process_statuses": [item["result"]["status"] for item in records],
            "eligible": equal and status in ("pass", "fail"),
        }
    _write_json(output / "results.json", aggregate)
    return aggregate
