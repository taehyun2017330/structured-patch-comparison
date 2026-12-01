"""Stage 1: collect local patches, screen them, and build a generic inventory.

This module executes only explicitly declared available tests. It performs no
candidate retrieval, model calls, benchmark discovery, or reserved evaluation.
"""

import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import shutil
import signal
import stat
import subprocess
import tempfile
import time

from scripts.compare_candidates import parse_patch
from .inventory import build_inventory, lexical_tokens, read_source


SKIP_DIRS = {".git", "__pycache__", ".venv"}
DEFAULT_COPY_BYTES = 64 * 1024 * 1024
MAX_PROCESS_LOG_BYTES = 1024 * 1024


def _positive(value, name):
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(name + " must be a positive integer")
    return value


def _relative(value):
    if not isinstance(value, str) or not value or "\\" in value:
        raise ValueError("context path must be a relative POSIX path")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in ("", ".", "..") for part in value.split("/")):
        raise ValueError("unsafe context path: " + value)
    if any(part in SKIP_DIRS for part in path.parts):
        raise ValueError("context references an excluded directory")
    return path.as_posix()


def _scan_tree(root, max_bytes, max_files):
    files, total = [], 0
    if root.is_symlink():
        raise ValueError("source tree root is a symlink")
    for directory, dirs, names in os.walk(root, followlinks=False):
        directory = Path(directory)
        for name in list(dirs):
            target = directory / name
            if target.is_symlink():
                raise ValueError("symlink in source tree: " + str(target.relative_to(root)))
            if name in SKIP_DIRS:
                dirs.remove(name)
        dirs.sort()
        for name in sorted(names):
            target = directory / name
            mode = target.lstat().st_mode
            if not stat.S_ISREG(mode):
                raise ValueError("non-regular file in source tree: " + str(target.relative_to(root)))
            # A Git worktree uses a .git file, rather than a directory.
            if name in SKIP_DIRS or name.endswith((".pyc", ".pyo")):
                continue
            total += target.stat().st_size
            files.append(target.relative_to(root))
            if total > max_bytes or len(files) > max_files:
                raise ValueError("source copy budget exceeded")
    return files, total


def _copy_tree(source, destination, limits):
    files, total = _scan_tree(source, limits[0], limits[1])
    destination.mkdir(parents=True)
    for directory, dirs, _ in os.walk(source, followlinks=False):
        dirs[:] = [name for name in dirs if name not in SKIP_DIRS]
        (destination / Path(directory).relative_to(source)).mkdir(parents=True, exist_ok=True)
    for relative in files:
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / relative, target)
    return {"files": len(files), "bytes": total, "skipped_directories": sorted(SKIP_DIRS)}


def _file_sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _snapshot_hash(snapshot):
    return hashlib.sha256(json.dumps(snapshot, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _protected_snapshot(root, paths, limits):
    """Protect complete directory membership as well as file bytes and modes."""
    snapshot, total = {}, 0

    def add(target):
        nonlocal total
        relative = target.relative_to(root).as_posix()
        if relative in snapshot:
            return
        if target.is_symlink():
            raise ValueError("symlink in protected available-test path: " + relative)
        if not target.exists():
            snapshot[relative] = {"type": "missing"}
            return
        mode = target.stat().st_mode
        if stat.S_ISDIR(mode):
            snapshot[relative] = {"type": "directory", "mode": stat.S_IMODE(mode)}
        elif stat.S_ISREG(mode):
            total += target.stat().st_size
            if total > limits[0] or len(snapshot) >= limits[1]:
                raise ValueError("protected available-test snapshot budget exceeded")
            snapshot[relative] = {"type": "file", "mode": stat.S_IMODE(mode), "sha256": _file_sha256(target)}
        else:
            raise ValueError("non-regular protected available-test path: " + relative)

    for name in paths:
        target = root / name
        for parent in target.parents:
            if parent == root:
                break
            if parent.is_symlink():
                raise ValueError("symlink parent of protected available-test path")
        add(target)
        if target.is_dir():
            for directory, dirs, names in os.walk(target, followlinks=False):
                for child in sorted(dirs + names):
                    add(Path(directory) / child)
                    if len(snapshot) > limits[1]:
                        raise ValueError("protected available-test snapshot budget exceeded")
    return snapshot


def _source_snapshot(root, limits):
    files, _ = _scan_tree(root, limits[0], limits[1])
    return {path.as_posix(): {"sha256": _file_sha256(root / path),
                             "mode": stat.S_IMODE((root / path).stat().st_mode)} for path in files}


def _driver_snapshot(paths):
    result = {}
    for name in paths:
        try:
            result[name] = _file_sha256(name)
        except OSError:
            result[name] = None
    return result


def _command_protection(command, base, python, declared):
    protected, drivers = set(declared), {}
    for argument in command:
        interpreter_argument = argument in ("{python}", python)
        if "{checkout}" not in argument and not interpreter_argument:
            # A fixed path into the original tree would run/import original
            # sources for every candidate. Require the fresh-copy placeholder.
            for value in (argument, argument.split("=", 1)[-1]):
                literal = Path(value)
                if literal.is_absolute() and (literal.is_relative_to(base) or literal.resolve().is_relative_to(base)):
                    raise ValueError("available-test paths inside base_dir must use {checkout}")
        rendered = argument.replace("{python}", python).replace("{checkout}", str(base))
        path = Path(rendered.split("=", 1)[-1] if rendered.startswith("-") and "=" in rendered else rendered)
        target = path if path.is_absolute() else base / path
        try:
            if not target.is_file():
                continue
            target = target.resolve()
            if target.is_relative_to(base) and not interpreter_argument:
                protected.add(target.relative_to(base).as_posix())
            if path.is_absolute():
                drivers[str(target)] = _file_sha256(target)
                # Preserve the invoked alias too: a retargeted executable or
                # adapter symlink must not evade the resolved-file fingerprint.
                drivers[str(path.absolute())] = _file_sha256(path)
        except OSError:
            continue  # Arbitrary -c source and other non-path arguments are ordinary argv text.
    return sorted(protected), drivers


def _process(command, cwd, timeout, environment=None):
    """Bound elapsed time and capture output on disk; kill descendants on timeout."""
    started = time.monotonic()
    result = {"command": command, "cwd": str(cwd), "exit_code": None,
              "timed_out": False, "output_limit": False, "spawn_error": None}
    env = os.environ.copy()
    for name in list(env):
        if name.startswith("GIT_"):
            env.pop(name)
    env.update({"PYTHONDONTWRITEBYTECODE": "1", "PYTHONHASHSEED": "0",
                "PYTHONNOUSERSITE": "1",
                "PYTHONPATH": str(cwd), "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CEILING_DIRECTORIES": str(Path(cwd).parent)})
    if environment:
        env.update(environment)
    with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
        try:
            process = subprocess.Popen(command, cwd=cwd, env=env, stdout=stdout, stderr=stderr,
                                       stdin=subprocess.DEVNULL, start_new_session=True)
            try:
                while process.poll() is None:
                    if any(os.fstat(handle.fileno()).st_size > MAX_PROCESS_LOG_BYTES for handle in (stdout, stderr)):
                        result["output_limit"] = True
                        break
                    if time.monotonic() - started > timeout:
                        result["timed_out"] = True
                        break
                    time.sleep(0.01)
                if result["timed_out"] or result["output_limit"]:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                result["exit_code"] = process.wait()
            finally:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        except OSError as error:
            result["spawn_error"] = type(error).__name__ + ": " + str(error)
        for label, handle in (("stdout", stdout), ("stderr", stderr)):
            size = os.fstat(handle.fileno()).st_size
            handle.seek(max(0, size - 65536))
            result[label] = handle.read().decode("utf-8", errors="replace")
            result[label + "_truncated"] = size > 65536
            result[label + "_bytes"] = size
            if size > MAX_PROCESS_LOG_BYTES:
                result["output_limit"] = True
    result["elapsed_seconds"] = round(time.monotonic() - started, 6)
    return result


def _classify(result, available):
    """A nonzero process exit alone is not evidence of behavioral failure."""
    result["classification"] = "unknown"
    result["receipt"] = None
    if result["timed_out"] or result["spawn_error"] or result["output_limit"]:
        result["reason"] = "output_limit" if result["output_limit"] else "timeout" if result["timed_out"] else "spawn_error"
        return
    try:
        receipt = json.loads(result["stdout"].strip().splitlines()[-1])
    except (ValueError, IndexError):
        result["reason"] = "missing_or_invalid_test_receipt"
        return
    if not isinstance(receipt, dict):
        result["reason"] = "invalid_test_receipt"
        return
    result["receipt"] = receipt
    status = receipt.get("evaluation_status")
    counters = [receipt.get(key) for key in ("tests_executed", "failures", "errors", "skipped")]
    if any(type(value) is not int or value < 0 for value in counters) or counters[0] <= 0:
        result["reason"] = "error_or_empty_test_receipt"
        return
    count, failures, errors, skipped = counters
    if failures + errors + skipped > count:
        result["reason"] = "inconsistent_test_counts"
        return
    if available.get("expected_tests") is not None and count != available["expected_tests"]:
        result["reason"] = "unexpected_test_count"
        return
    if errors or skipped or status not in ("pass", "fail"):
        result["reason"] = "test_errors_or_skips"
        return
    if (status == "pass" and failures) or (status == "fail" and not failures):
        result["reason"] = "receipt_failure_count_mismatch"
        return
    allowed = available["pass_exit_codes"] if status == "pass" else available["failure_exit_codes"]
    if result["exit_code"] not in allowed:
        result["reason"] = "receipt_exit_code_mismatch"
        return
    result["classification"] = status
    result["reason"] = "declared_test_receipt"


def _run_tests(checkout, output, available, python, limits, protection, drivers):
    runs = []
    for repeat in range(2):
        with tempfile.TemporaryDirectory(prefix="screen-", dir=output) as directory:
            fresh = Path(directory) / "checkout"
            _copy_tree(checkout, fresh, limits)
            command = [arg.replace("{python}", python).replace("{checkout}", str(fresh))
                       for arg in available["command"]]
            before_protected = _protected_snapshot(fresh, protection["effective_paths"], limits)
            before_source = _source_snapshot(fresh, limits)
            before_drivers = _driver_snapshot(drivers)
            if before_protected != protection["base_snapshot"] or before_drivers != drivers:
                result = {"command": command, "cwd": str(fresh), "exit_code": None,
                          "classification": "unknown", "receipt": None,
                          "reason": "protected_available_tests_changed" if before_protected != protection["base_snapshot"]
                          else "available_test_driver_changed", "process_started": False}
            else:
                result = _process(command, fresh, available["timeout_seconds"])
                result["process_started"] = True
                _classify(result, available)
            result["available_test_driver_sha256_before"] = before_drivers
            result["available_test_driver_sha256_after"] = _driver_snapshot(drivers)
            try:
                after_protected = _protected_snapshot(fresh, protection["effective_paths"], limits)
                after_source = _source_snapshot(fresh, limits)
                changed = sorted(path for path in before_source if before_source[path] != after_source.get(path))
                changed.extend(sorted(path for path in after_source.keys() - before_source.keys() if path.endswith(".py")))
                tracked_after = {path: after_source.get(path) for path in before_source}
                tracked_after.update({path: after_source[path] for path in after_source.keys() - before_source.keys()
                                      if path.endswith(".py")})
                result["source_integrity"] = {"before_sha256": _snapshot_hash(before_source),
                                              "after_sha256": _snapshot_hash(tracked_after), "changed_paths": changed,
                                              "new_non_python_fixture_paths": sorted(path for path in after_source.keys() - before_source.keys()
                                                                                     if not path.endswith(".py"))}
                result["protected_available_tests_sha256_after"] = _snapshot_hash(after_protected)
                if after_protected != protection["base_snapshot"]:
                    result.update({"classification": "unknown", "reason": "protected_available_tests_changed"})
                elif changed:
                    result.update({"classification": "unknown", "reason": "checkout_source_changed_during_tests"})
            except (ValueError, OSError) as error:
                result.update({"classification": "unknown", "reason": "source_integrity_unavailable", "integrity_error": str(error)})
            if result["available_test_driver_sha256_after"] != drivers:
                result.update({"classification": "unknown", "reason": "available_test_driver_changed"})
            result["repeat"] = repeat + 1
            runs.append(result)
    classifications = [run["classification"] for run in runs]
    aggregate = "pass" if classifications == ["pass", "pass"] else (
        "fail" if classifications == ["fail", "fail"] else "unknown")
    counts = {run["receipt"]["tests_executed"] for run in runs if run["classification"] != "unknown"}
    if len(counts) != 1:
        aggregate = "unknown"
    return {"classification": aggregate, "runs": runs,
            "reason": "repeated_consistent_result" if aggregate != "unknown" else "unknown_or_unstable_result"}


def _choose(eligible, size, strategy, tokens):
    baseline = eligible[:size]
    selected = baseline[:]
    if strategy == "change_jaccard" and eligible:
        selected = [eligible[0]]
        while len(selected) < min(size, len(eligible)):
            def distance(cid, chosen):
                union = tokens[cid] | tokens[chosen]
                return 1 - len(tokens[cid] & tokens[chosen]) / len(union) if union else 0.0
            remaining = [cid for cid in eligible if cid not in selected]
            # remaining is already hash ordered, so max preserves deterministic ties.
            selected.append(max(remaining, key=lambda cid: min(distance(cid, other) for other in selected)))
    return selected, baseline


def prepare(case, output, config):
    """Prepare a NEW stage directory and return a JSON-serializable manifest.

    Invalid declarations raise ValueError before any output is created. Screening
    problems produce ``status=stopped`` and an explicit ``stop_reason``. Available
    tests must emit a final JSON receipt with evaluation_status, tests_executed,
    failures, errors, and skipped, using the same contract as Stage 4.
    """
    if not isinstance(case, dict) or not isinstance(config, dict):
        raise ValueError("case and config must be objects")
    case_id, issue = case.get("case_id"), case.get("issue")
    if not isinstance(case_id, str) or not case_id or not isinstance(issue, str) or not issue:
        raise ValueError("case_id and issue must be nonempty strings")
    if not isinstance(case.get("base_dir"), str):
        raise ValueError("base_dir must be an absolute existing source directory")
    base = Path(case["base_dir"])
    if not base.is_absolute() or not base.is_dir() or base.is_symlink():
        raise ValueError("base_dir must be an absolute existing non-symlink source directory")
    base = base.resolve()
    output = Path(output).absolute()
    if output.exists() or output.is_symlink():
        raise ValueError("stage1 output must be new")
    if output.resolve().is_relative_to(base):
        raise ValueError("stage1 output must be outside base_dir")
    python = case.get("python")
    if not isinstance(python, str) or not Path(python).is_absolute() or not Path(python).is_file() or not os.access(python, os.X_OK):
        raise ValueError("python must name an absolute executable")
    cap = _positive(config.get("max_candidates", 20), "max_candidates")
    size = _positive(config.get("pool_size", 2), "pool_size")
    if size < 2 or cap < size:
        raise ValueError("pool_size must be >= 2 and <= max_candidates")
    if config.get("repeats", 2) != 2:
        raise ValueError("stage1 requires exactly two repeats")
    strategy = config.get("strategy", "first")
    if strategy not in ("first", "change_jaccard"):
        raise ValueError("unsupported candidate selection strategy")
    limits = (_positive(config.get("max_copy_bytes", DEFAULT_COPY_BYTES), "max_copy_bytes"),
              _positive(config.get("max_copy_files", 10000), "max_copy_files"))
    context_cap = _positive(config.get("max_context_bytes", 1024 * 1024), "max_context_bytes")
    patch_cap = _positive(config.get("max_patch_bytes", 1024 * 1024), "max_patch_bytes")
    available = case.get("available_tests")
    if not isinstance(available, dict):
        raise ValueError("available_tests must be declared")
    available = dict(available)
    command = available.get("command")
    if not isinstance(command, list) or not command or any(not isinstance(x, str) or not x for x in command):
        raise ValueError("available_tests.command must be a nonempty argv list")
    timeout = available.get("timeout_seconds")
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("available tests require a positive finite timeout")
    for name in ("pass_exit_codes", "failure_exit_codes"):
        codes = available.get(name)
        if not isinstance(codes, list) or not codes or any(type(x) is not int or x < 0 or x > 255 for x in codes):
            raise ValueError(name + " must be a nonempty list of ordinary exit codes")
    if set(available["pass_exit_codes"]) & set(available["failure_exit_codes"]):
        raise ValueError("pass and failure exit codes must be disjoint")
    if available.get("result_protocol", "json-receipt-v1") != "json-receipt-v1":
        raise ValueError("available tests require json-receipt-v1")
    available["result_protocol"] = "json-receipt-v1"
    protected_paths = available.get("protected_paths")
    if not isinstance(protected_paths, list) or not protected_paths:
        raise ValueError("available_tests.protected_paths must explicitly list available-test files/directories")
    protected_paths = sorted({_relative(name) for name in protected_paths})
    if any(not (base / name).exists() for name in protected_paths):
        raise ValueError("available_tests.protected_paths must exist in the original source")
    available["protected_paths"] = protected_paths
    effective_protected_paths, driver_hashes = _command_protection(command, base, python, protected_paths)
    if available.get("expected_tests") is not None:
        _positive(available["expected_tests"], "available_tests.expected_tests")
    contexts = case.get("context_files", [])
    if not isinstance(contexts, list):
        raise ValueError("context_files must be a list")
    contexts = {_relative(path) for path in contexts}
    inputs = case.get("candidates")
    if not isinstance(inputs, list):
        raise ValueError("candidates must be a list")
    for candidate in inputs:
        if not isinstance(candidate, dict) or not isinstance(candidate.get("source"), str):
            raise ValueError("each candidate requires a local patch and source string")
        if not isinstance(candidate.get("patch"), str) or not Path(candidate["patch"]).is_absolute():
            raise ValueError("candidate patch paths must be absolute")

    output.mkdir(parents=True)
    (output / "patches").mkdir()
    manifest = {"schema_version": 1, "stage": "stage1_candidates", "status": "stopped", "stop_reason": None,
                "case_id": case_id, "issue": issue, "python": python, "base_checkout": str(output / "checkouts" / "base"),
                "candidates": [], "baseline_candidates": [], "inventory": [], "public_context": [], "available_tests": available,
                "available_test_driver_sha256": driver_hashes,
                "source_manifest": {"collection": "local-origin", "retrieval": "none",
                                    "description": "Caller-supplied local patch files; no automatic external collection.",
                                    "inputs": [{"input_index": index, "patch": candidate["patch"],
                                                "source": candidate["source"], "origin": "local-origin", "status": "pending"}
                                               for index, candidate in enumerate(inputs)]},
                "screening": [], "config": {"max_candidates": cap, "pool_size": size, "repeats": 2,
                                            "strategy": strategy, "max_copy_bytes": limits[0],
                                            "max_copy_files": limits[1], "max_context_bytes": context_cap,
                                            "max_patch_bytes": patch_cap, "max_process_log_bytes": MAX_PROCESS_LOG_BYTES},
                "selection": {"strategy": strategy, "ordering": "ascending_patch_sha256",
                              "measure": "lexical file + changed-base-function Jaccard; not semantic diversity",
                              "candidate_ids": [], "baseline_candidate_ids": [],
                              "baseline_strategy": "first", "equal_size": True},
                "hunk_accounting": {"total_hunks": 0, "assigned_hunks": 0, "unresolved_hunks": []}}

    def finish(reason=None):
        manifest["stop_reason"] = reason
        manifest["status"] = "stopped" if reason else "ready"
        (output / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
        return manifest

    try:
        manifest["base_copy"] = _copy_tree(base, Path(manifest["base_checkout"]), limits)
    except (ValueError, OSError) as error:
        for record in manifest["source_manifest"]["inputs"]:
            record.update({"status": "not_screened", "reason": "base_copy_rejected"})
        return finish("base_copy_rejected: " + str(error))
    base = Path(manifest["base_checkout"])
    protection = {"declared_paths": protected_paths, "effective_paths": effective_protected_paths,
                  "boundary": "Caller declares the complete suite/config/fixtures; snapshots are operational integrity checks, not adversarial isolation."}
    try:
        protection["base_snapshot"] = _protected_snapshot(base, effective_protected_paths, limits)
        if any(item["type"] == "missing" for item in protection["base_snapshot"].values()):
            raise ValueError("protected available-test path was not copied")
        protection["base_sha256"] = _snapshot_hash(protection["base_snapshot"])
        manifest["available_test_protection"] = protection
    except (ValueError, OSError) as error:
        for record in manifest["source_manifest"]["inputs"]:
            record.update({"status": "not_screened", "reason": "available_test_protection_rejected"})
        return finish("available_test_protection_rejected: " + str(error))
    unique = {}
    for index, candidate in enumerate(inputs):
        record = manifest["source_manifest"]["inputs"][index]
        patch = Path(candidate["patch"])
        try:
            if patch.is_symlink() or not patch.is_file():
                raise ValueError("patch must be a regular non-symlink file")
            if patch.stat().st_size > patch_cap:
                raise ValueError("patch byte budget exceeded")
            payload = patch.read_bytes()
            digest = hashlib.sha256(payload).hexdigest()
            cid = "candidate_" + digest
            record.update({"sha256": digest, "candidate_id": cid})
            if cid in unique:
                record.update({"status": "excluded", "reason": "duplicate_patch_sha256"})
                unique[cid]["provenance"].append(index)
                continue
            saved = output / "patches" / (digest + ".patch")
            saved.write_bytes(payload)
            unique[cid] = {"candidate_id": cid, "sha256": digest, "patch": str(saved),
                           "checkout": str(output / "checkouts" / cid), "provenance": [index],
                           "payload": payload, "record": record}
        except (ValueError, OSError) as error:
            record.update({"status": "excluded", "reason": "invalid_patch_input", "detail": str(error)})

    manifest["base_tests"] = _run_tests(base, output, available, python, limits, protection, driver_hashes)
    if manifest["base_tests"]["classification"] == "unknown":
        for item in unique.values():
            item["record"].update({"status": "not_screened", "reason": "base_available_tests_unknown"})
        return finish("base_available_tests_unknown")
    expected_tests = manifest["base_tests"]["runs"][0]["receipt"]["tests_executed"]
    candidate_available = {**available, "expected_tests": expected_tests}
    manifest["screening_test_count"] = {"expected_tests": expected_tests,
                                        "origin": "declared" if "expected_tests" in available else "consistent_base_repeats"}
    parsed, eligible, tokens = {}, [], {}
    for number, (cid, candidate) in enumerate(sorted(unique.items(), key=lambda pair: pair[1]["sha256"])):
        record = candidate["record"]
        if number >= cap:
            record.update({"status": "excluded", "reason": "max_candidates_screen_cap"})
            continue
        screen = {"candidate_id": cid, "sha256": candidate["sha256"], "status": "excluded"}
        manifest["screening"].append(screen)
        try:
            diffs = parse_patch(candidate["payload"].decode("utf-8"))
            if not any(diff["hunks"] for diff in diffs):
                raise ValueError("patch has no text hunks")
            for diff in diffs:
                if not diff["hunks"]:
                    raise ValueError("metadata-only file change is unsupported")
                if any("120000" in meta or "160000" in meta for meta in diff["metadata"]):
                    raise ValueError("symlink and submodule patches are unsupported")
            _copy_tree(base, Path(candidate["checkout"]), limits)
            for check in (True, False):
                command = ["git", "apply", "--whitespace=nowarn"] + (["--check"] if check else []) + ["--", candidate["patch"]]
                applied = _process(command, candidate["checkout"], min(timeout, 30))
                screen["apply_check" if check else "apply"] = applied
                if applied["timed_out"] or applied["spawn_error"] or applied["output_limit"] or applied["exit_code"] != 0:
                    raise ValueError("patch_apply_check_failed" if check else "patch_apply_failed")
            _scan_tree(Path(candidate["checkout"]), limits[0], limits[1])
            candidate_protected = _protected_snapshot(Path(candidate["checkout"]), effective_protected_paths, limits)
            screen["protected_available_tests_sha256"] = _snapshot_hash(candidate_protected)
            if candidate_protected != protection["base_snapshot"]:
                screen["reason"] = "protected_available_tests_changed"
                record.update({"status": "excluded", "reason": screen["reason"]})
                continue
            screen["available_tests"] = _run_tests(Path(candidate["checkout"]), output, candidate_available, python, limits,
                                                   protection, driver_hashes)
            classification = screen["available_tests"]["classification"]
            if classification != "pass":
                screen["reason"] = "available_tests_" + classification
                record.update({"status": "excluded", "reason": screen["reason"]})
                continue
            tokens[cid] = lexical_tokens(base, diffs)
            parsed[cid] = diffs
            eligible.append(cid)
            screen["status"] = "eligible"
            record["status"] = "eligible"
        except (ValueError, UnicodeError, OSError, SyntaxError) as error:
            screen.update({"reason": "patch_preparation_rejected", "detail": str(error)})
            record.update({"status": "excluded", "reason": screen["reason"], "detail": str(error)})
    if _driver_snapshot(driver_hashes) != driver_hashes:
        return finish("available_test_driver_changed")
    chosen, baseline = _choose(eligible, size, strategy, tokens)
    manifest["selection"].update({"candidate_ids": chosen, "baseline_candidate_ids": baseline,
                                  "eligible_candidate_ids": eligible,
                                  "lexical_tokens": {cid: sorted(value) for cid, value in tokens.items()}})
    for cid in eligible:
        unique[cid]["record"].update({"status": "admitted" if cid in chosen else "excluded",
                                    "reason": "selected_pool" if cid in chosen else "pool_size_selection"})
    manifest["candidates"] = [{key: unique[cid][key] for key in ("candidate_id", "checkout", "patch", "sha256")}
                              for cid in chosen]
    manifest["baseline_candidates"] = [{key: unique[cid][key] for key in ("candidate_id", "checkout", "patch", "sha256")}
                                       for cid in baseline]
    if len(chosen) < size:
        return finish("insufficient_available_test_passing_candidates")
    try:
        inventory, accounting = build_inventory(base, manifest["candidates"], parsed)
        manifest["inventory"], manifest["hunk_accounting"] = inventory, accounting
        for cid in chosen:
            contexts.update(diff["old_path"] for diff in parsed[cid] if diff["old_path"] is not None)
        public = [{"id": "issue", "path": None, "text": issue}]
        public.extend({"id": "source:" + path, "path": path, "text": read_source(base, path)}
                      for path in sorted(contexts))
        if sum(len(item["text"].encode("utf-8")) for item in public) > context_cap:
            return finish("public_context_byte_budget_exceeded")
        manifest["public_context"] = public
    except (ValueError, UnicodeError, OSError, SyntaxError) as error:
        return finish("inventory_or_context_rejected: " + str(error))
    return finish()


__all__ = ["prepare"]
