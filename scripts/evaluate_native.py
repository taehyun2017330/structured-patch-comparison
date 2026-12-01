"""Isolated post-lock native diagnostic; never an official Docker reproduction.

Prerequisites:
* A later explicit authorization, with RUN_STATUS.json experiments_enabled=true.
* Both experiment 003 locks, finalized results, and generation-freeze hashes.
* evaluation-input-lock.files binds results, selection lock, generation freeze,
  public issue, sources manifest, screening manifest, base archive, and patches.
* Host Python has pyarrow; .venv-sympy/bin/python reports Python 3.9.23.
* Pinned local archive, public prediction downloads, and evaluator-only parquet.

After those prerequisites, the separately authorized command is:
    python3 scripts/evaluate_native.py --authorized-after-lock
Use --attempt attempt2 (or attempt3) for an explicitly authorized compatibility
rerun. Each attempt has a separate immutable report and private workspace.

Gold fields, test identities, patches, commands, and raw output stay below
data/evaluator_only. The public report contains aggregate diagnostic evidence.
No generated tests, probes, or prompts are imported or used by this evaluator.
"""

import argparse
import ast
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import signal
import subprocess
import tarfile
import time
import traceback


ROOT = Path(__file__).resolve().parents[1]
CASE = "sympy__sympy-11400"
EXP = ROOT / "experiments/003-harness-correction"
PRIVATE = ROOT / "data/evaluator_only"
PYTHON = ROOT / ".venv-sympy/bin/python"
LABEL = "native diagnostic, not official SWE-bench Docker reproduction"
DATA_REV = "6ec7bb89b9342f664a54a6e0a6ea6501d3437cc2"
PATCH_REV = "05ad61feb9c9f334dc340baea7c4f31cf7854274"
TIMEOUT = 120
STATUSES = {
    "ok": "pass", "F": "fail", "E": "error", "f": "xfail",
    "X": "xpass", "s": "skip", "w": "skip", "T": "skip", "K": "skip",
}


class InvalidEvaluation(RuntimeError):
    """The message is a fixed public reason code, without protected details."""


def require(condition, reason):
    if not condition:
        raise InvalidEvaluation(reason)


def attempt_paths(attempt=None):
    require(attempt in (None, "attempt2", "attempt3"), "invalid_evaluation_attempt")
    suffix = "-" + attempt if attempt else ""
    return (PRIVATE / ("native-work/003-harness-correction" + suffix),
            EXP / ("native-evaluation" + suffix + ".json"))


def sha(path):
    result = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


def dump(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("x") as handle:
        json.dump(value, handle, indent=2)
        handle.write("\n")
    try:
        # A hard link publishes the complete file atomically without replacement.
        os.link(temporary, path)
    finally:
        temporary.unlink()


def load(path):
    return json.loads(path.read_text())


def require_experiments_enabled():
    path = ROOT / "RUN_STATUS.json"
    require(path.is_file(), "experiment_authorization_missing")
    status = load(path)
    require(status.get("experiments_enabled") is True and status.get("mode") != "setup_only",
            "experimentation_disabled_by_run_status")


@contextmanager
def exclusive_run():
    lock = PRIVATE / "native-work/003-harness-correction.running"
    lock.parent.mkdir(parents=True, exist_ok=True)
    try:
        descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        raise InvalidEvaluation("native_evaluator_already_running") from None
    try:
        yield
    finally:
        os.close(descriptor)
        lock.unlink()


def local_file(relative):
    require(isinstance(relative, str), "invalid_locked_path")
    parts = PurePosixPath(relative).parts
    require(bool(parts) and not relative.startswith("/") and ".." not in parts
            and str(PurePosixPath(relative)) == relative, "invalid_locked_path")
    path = ROOT / relative
    require(not any(p.is_symlink() for p in (path, *path.parents) if p != ROOT),
            "symlink_in_locked_path")
    require(path.is_file(), "locked_file_missing")
    return path


def check_hashes(files):
    require(isinstance(files, dict) and bool(files), "missing_locked_hashes")
    for relative, expected in files.items():
        require(isinstance(expected, str) and re.fullmatch(r"[0-9a-f]{64}", expected),
                "invalid_locked_hash")
        require(sha(local_file(relative)) == expected, "locked_file_hash_mismatch")


def check_download(entry):
    require(isinstance(entry, dict), "missing_source_download")
    path = local_file(entry["path"])
    require(sha(path) == entry["sha256"] and path.stat().st_size == entry["bytes"],
            "pinned_source_download_changed")
    return path


def verify_locks():
    """All selection/input integrity checks precede importing or reading parquet."""
    lock_path = EXP / "evaluation-input-lock.json"
    selection_path = EXP / "selection-lock.json"
    require(lock_path.is_file() and selection_path.is_file(), "selection_locks_missing")
    require(not lock_path.is_symlink() and not selection_path.is_symlink(), "selection_lock_is_symlink")
    lock = load(lock_path)
    require(lock.get("case_id") == CASE, "wrong_locked_case")
    files = lock.get("files")
    check_hashes(files)
    required = {
        "experiments/003-harness-correction/results.json",
        "experiments/003-harness-correction/selection-lock.json",
        "experiments/003-harness-correction/generation-freeze.json",
        "data/public/" + CASE + "/issue.json",
        "sources/manifest.json", "experiments/001-feasibility/screening.json",
    }
    require(required <= set(files), "incomplete_evaluation_input_lock")
    selection = load(selection_path)
    require(selection.get("results_sha256") == sha(EXP / "results.json")
            and selection.get("selection_code_sha256") == sha(ROOT / "scripts/selection.py"),
            "invalid_selection_lock")
    freeze = load(EXP / "generation-freeze.json")
    require(freeze.get("case_id") == CASE, "wrong_generation_freeze_case")
    # Hash bytes only; never deserialize or execute generated artifacts.
    check_hashes(freeze.get("files"))
    result = load(EXP / "results.json")
    require(result.get("case_id") == CASE, "wrong_selection_result_case")
    selections = {"baseline": result["baseline"]["selected_candidate"]}
    selections.update({arm: result["arms"][arm]["selected_candidate"]
                       for arm in ("ordinary", "difference")})
    require(lock.get("selections") == selections, "locked_selections_mismatch")

    matches = [c for c in load(ROOT / "experiments/001-feasibility/screening.json")
               if c["instance_id"] == CASE]
    require(len(matches) == 1, "ambiguous_screening_case")
    case = matches[0]
    require(case.get("status") == "eligible_native", "case_not_eligible")
    require(case["base_commit"] == lock.get("base_commit"), "locked_base_mismatch")
    issue = load(ROOT / "data/public" / CASE / "issue.json")
    require(issue["base_commit"] == case["base_commit"] and issue["repo"] == "sympy/sympy",
            "public_case_provenance_mismatch")
    candidates = [{k: c[k] for k in ("candidate_id", "sha256", "path")}
                  for c in case["candidates"]]
    require(lock.get("candidates") == candidates, "locked_candidates_mismatch")
    ids = [c["candidate_id"] for c in candidates]
    require(len(ids) >= 2 and len(set(ids)) == len(ids)
            and set(selections.values()) <= set(ids), "invalid_candidate_pool")
    for arm in (result["baseline"], result["arms"]["ordinary"], result["arms"]["difference"]):
        require(arm.get("candidate_order") == ids and not arm.get("infrastructure_errors"),
                "incomplete_or_changed_selection")
    source = load(ROOT / "sources/manifest.json")
    require(source.get("dataset_revision") == DATA_REV and source.get("patch_revision") == PATCH_REV,
            "source_revision_mismatch")
    downloads = {d["path"]: d for d in source["downloads"]}
    for candidate in candidates:
        require(candidate["path"] in files and files[candidate["path"]] == candidate["sha256"],
                "candidate_not_bound_by_lock")
        require(candidate["candidate_id"] == candidate["sha256"][:12], "invalid_candidate_identity")
        provenance = source["candidate_provenance"][CASE + "/" + candidate["candidate_id"]]
        prediction_path = "sources/" + provenance + ".jsonl"
        entry = downloads[prediction_path]
        require(entry["url"] == "https://raw.githubusercontent.com/SWE-bench/experiments/"
                + PATCH_REV + "/evaluation/lite/" + provenance + "/all_preds.jsonl",
                "candidate_source_url_mismatch")
        predictions = check_download(entry)
        patches = [r["model_patch"] for r in
                   (json.loads(line) for line in predictions.read_text().splitlines() if line.strip())
                   if r["instance_id"] == CASE]
        require(bool(patches) and all(hashlib.sha256(p.encode()).hexdigest() == candidate["sha256"]
                                      for p in patches), "candidate_source_patch_mismatch")
    archive_entry = case["archive"]
    require(archive_entry["path"] in files and files[archive_entry["path"]] == archive_entry["sha256"],
            "base_archive_not_bound_by_lock")
    require(archive_entry["url"] == "https://codeload.github.com/sympy/sympy/tar.gz/" + case["base_commit"],
            "base_archive_provenance_mismatch")
    archive = check_download(archive_entry)
    parquet_entry = downloads["data/evaluator_only/swe-bench-lite-test.parquet"]
    require(parquet_entry["url"] == "https://huggingface.co/datasets/princeton-nlp/SWE-bench_Lite/resolve/"
            + DATA_REV + "/data/test-00000-of-00001.parquet", "dataset_url_mismatch")
    # Byte verification does not decode gold fields.
    parquet = check_download(parquet_entry)
    return lock, case, archive, parquet


def test_identity(value, allow_bare=False):
    require(isinstance(value, str), "invalid_reserved_test_identity")
    if allow_bare and re.fullmatch(r"test_[A-Za-z0-9_]+", value):
        return value
    match = re.fullmatch(r"(sympy/[A-Za-z0-9_./-]+\.py)(?:::|:)(test_[A-Za-z0-9_]+)", value)
    require(match is not None, "unsupported_reserved_test_identity")
    module, function = match.groups()
    require(".." not in PurePosixPath(module).parts, "invalid_reserved_module_path")
    return module + "::" + function


def test_patch_modules(patch):
    """Index only canonical Python modules named by the pinned test patch."""
    modules = set()
    for line in patch.read_text().splitlines():
        if not line.startswith("+++ "):
            continue
        path = line[4:].split("\t", 1)[0]
        if path == "/dev/null":
            continue
        require(path.startswith("b/"), "unsupported_test_patch_path")
        module = path[2:]
        parts = PurePosixPath(module).parts
        require(bool(parts) and ".." not in parts and not module.startswith("/")
                and str(PurePosixPath(module)) == module, "invalid_reserved_module_path")
        if module.startswith("sympy/") and module.endswith(".py"):
            modules.add(module)
    require(bool(modules), "reserved_test_patch_has_no_python_modules")
    return sorted(modules)


def normalize_reserved(groups, checkout, modules):
    """Resolve bare names without importing tests or using execution outcomes."""
    values = [value for group in groups.values() for value in group]
    index = {}
    if any("::" not in value for value in values):
        for module in modules:
            path = checkout / module
            require(path.is_file() and not path.is_symlink(), "reserved_module_missing")
            try:
                tree = ast.parse(path.read_text(), filename=module)
            except (SyntaxError, UnicodeError):
                raise InvalidEvaluation("reserved_module_static_index_failed") from None
            # Nested functions and class methods are not native module tests.
            names = {node.name for node in tree.body
                     if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                     and re.fullmatch(r"test_[A-Za-z0-9_]+", node.name)}
            for name in names:
                index.setdefault(name, []).append(module + "::" + name)
    normalized = {}
    for field, group in groups.items():
        normalized[field] = []
        for value in group:
            identity = test_identity(value, allow_bare=True)
            if "::" not in identity:
                matches = index.get(identity, [])
                require(len(matches) == 1, "reserved_bare_identity_missing_or_ambiguous")
                identity = matches[0]
            normalized[field].append(identity)
    identities = [value for group in normalized.values() for value in group]
    require(len(set(identities)) == len(identities), "duplicate_normalized_reserved_tests")
    return normalized


def read_gold(parquet, case, work):
    import pyarrow.parquet as pq
    rows = pq.read_table(parquet, columns=["instance_id", "repo", "base_commit", "patch",
                                          "test_patch", "FAIL_TO_PASS", "PASS_TO_PASS"],
                         filters=[("instance_id", "=", CASE)]).to_pylist()
    require(len(rows) == 1, "reserved_case_not_unique")
    row = rows[0]
    require(row["base_commit"] == case["base_commit"] and row["repo"] == "sympy/sympy",
            "reserved_case_provenance_mismatch")
    groups = {}
    for field in ("FAIL_TO_PASS", "PASS_TO_PASS"):
        values = json.loads(row[field]) if isinstance(row[field], str) else row[field]
        require(isinstance(values, list), "invalid_reserved_test_list")
        groups[field] = [test_identity(v, allow_bare=True) for v in values]
    all_ids = groups["FAIL_TO_PASS"] + groups["PASS_TO_PASS"]
    require(bool(groups["FAIL_TO_PASS"]) and len(set(all_ids)) == len(all_ids),
            "empty_or_duplicate_reserved_tests")
    require(isinstance(row["patch"], str) and bool(row["patch"].strip())
            and isinstance(row["test_patch"], str) and bool(row["test_patch"].strip()),
            "reserved_patch_missing")
    (work / "reference.patch").write_text(row["patch"])
    (work / "test.patch").write_text(row["test_patch"])
    dump(work / "reserved-tests.json", groups)
    return groups


def extract_pristine(archive, commit, work):
    expected = "sympy-" + commit
    destination = work / "archive"
    destination.mkdir()
    with tarfile.open(archive) as handle:
        members = handle.getmembers()
        require(sum(m.size for m in members) <= 300_000_000, "archive_size_limit")
        seen = set()
        for member in members:
            name = member.name.rstrip("/")
            parts = PurePosixPath(name).parts
            require(bool(parts) and parts[0] == expected and not name.startswith("/")
                    and ".." not in parts and str(PurePosixPath(name)) == name
                    and name not in seen and (member.isfile() or member.isdir()),
                    "unsafe_archive_entry")
            seen.add(name)
        for member in members:
            target = destination / member.name
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with handle.extractfile(member) as source, target.open("xb") as output:
                    shutil.copyfileobj(source, output)
                target.chmod(member.mode & 0o777)
    return destination / expected


def protected_snapshot(directory):
    """Repairs must preserve preexisting tests and execution configuration."""
    protected_dirs = {"test", "tests", "testing", "benchmarks", ".github", ".git", "requirements", "scripts", "bin"}
    protected_names = {"conftest.py", "setup.py", "setup.cfg", "pyproject.toml", "pytest.ini",
                       "tox.ini", "noxfile.py", "makefile", "make.bat", ".coveragerc", "runtests.py",
                       "runtests", "test", "doctest", "isympy", "test.py", "tests.py", "pytest.py", "pytest",
                       "sitecustomize.py", "usercustomize.py", ".travis.yml", "environment.yml", "environment.yaml"}
    snapshot = {}
    for path in directory.rglob("*"):
        require(not path.is_symlink(), "symlink_in_prepared_checkout")
        relative = path.relative_to(directory)
        name = path.name.lower()
        if path.is_file() and (set(p.lower() for p in relative.parts) & protected_dirs
                              or name in protected_names or name.startswith(("test_", "requirements", ".pytest", ".coverage"))
                              or name.endswith(("_test.py", "_tests.py"))):
            snapshot[str(relative)] = (sha(path), path.stat().st_mode & 0o777)
    return snapshot


def subprocess_record(command, checkout, output):
    env = dict(os.environ, PYTHONHASHSEED="0", PYTHONNOUSERSITE="1",
               PYTHONDONTWRITEBYTECODE="1", SYMPY_GROUND_TYPES="python")
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    start = time.monotonic()
    process = None
    timed_out = False
    old_sigterm = signal.getsignal(signal.SIGTERM)

    def terminated(signum, frame):
        raise InvalidEvaluation("evaluator_terminated")

    signal.signal(signal.SIGTERM, terminated)
    try:
        with output.open("x") as stream:
            process = subprocess.Popen(command, cwd=checkout, stdout=stream,
                                       stderr=subprocess.STDOUT, env=env, start_new_session=True)
            try:
                returncode = process.wait(timeout=TIMEOUT)
            except subprocess.TimeoutExpired:
                timed_out = True
                os.killpg(process.pid, signal.SIGKILL)
                returncode = process.wait()
    finally:
        # Kill descendants even when their parent completed before the timeout.
        if process is not None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
        signal.signal(signal.SIGTERM, old_sigterm)
    return {"command": command, "cwd": str(checkout), "returncode": returncode,
            "timed_out": timed_out, "elapsed_seconds": round(time.monotonic() - start, 3),
            "output_sha256": sha(output)}


def apply_patch(checkout, patch, label, work):
    for check in (True, False):
        stage = "check" if check else "apply"
        command = ["git", "apply", "--whitespace=nowarn"] + (["--check"] if check else []) + [str(patch)]
        result = subprocess_record(command, checkout, work / (label + "-" + stage + ".txt"))
        dump(work / (label + "-" + stage + ".json"), result)
        require(result["returncode"] == 0 and not result["timed_out"], "patch_application_invalid")


def parse_native(raw, reserved):
    """Parse unmodified SymPy PyTestReporter verbose output, failing closed.

    Module declarations and final aggregate counts must reconcile with every
    parsed test, including nonreserved tests in the requested modules. Only an
    actual verbose status establishes a reserved result; summaries alone cannot.
    """
    raw = re.sub(r"\x1b\[[0-9;]*m", "", raw)
    require(raw.count("tests finished:") == 1, "native_summary_missing_or_duplicate")
    require("Failed to import" not in raw and not re.search(r"(?:ModuleNotFoundError|ImportError):", raw),
            "native_import_error")
    summary = re.search(r"tests finished:\s*(.*?)\bin\s+\d+(?:\.\d+)?\s+seconds", raw, re.S)
    require(summary is not None, "native_summary_unparseable")
    count_labels = {"passed": "pass", "failed": "fail", "skipped": "skip", "exceptions": "error",
                    "expected to fail": "xfail", "expected to fail but passed": "xpass"}
    fields = re.sub(r"\s+", " ", summary.group(1)).strip().split(",")
    require(fields[-1] == "", "native_summary_separator_missing")
    fields.pop()
    counts = {key: 0 for key in count_labels.values()}
    seen_counts = set()
    for field in fields:
        count = re.fullmatch(r"(\d+) (passed|failed|skipped|exceptions|expected to fail|expected to fail but passed)",
                             field.strip())
        require(count is not None, "native_summary_unknown_count")
        key = count_labels[count.group(2)]
        require(key not in seen_counts, "native_summary_duplicate_count")
        seen_counts.add(key)
        counts[key] = int(count.group(1))
    require("pass" in seen_counts and fields[0].strip().endswith(" passed"), "native_summary_pass_count_missing")
    records = []
    modules = {}
    module = None
    pending = None
    fragments = []

    def finish_test():
        nonlocal pending, fragments
        if pending is None:
            return
        tail = "\n".join(fragments).rstrip()
        status = re.search(r"(?:^|\s)(ok|F|E|f|X|s|w|T|K)\s*$", tail)
        require(status is not None, "native_test_status_unparseable")
        records.append((module + "::" + pending, STATUSES[status.group(1)]))
        modules[module]["observed"] += 1
        pending, fragments = None, []

    for line in raw.splitlines():
        header = re.fullmatch(r"(sympy/[^\s:\[\]]+\.py)\[(\d+)\]\s*", line)
        if header:
            require(module is None and pending is None, "native_module_not_closed")
            module = header.group(1)
            require(module not in modules, "native_duplicate_module")
            modules[module] = {"declared": int(header.group(2)), "observed": 0}
            continue
        if module is None:
            continue
        close = re.search(r"\s*\[(?:OK|FAIL)\]\s*$", line)
        if close:
            line = line[:close.start()]
        entry = re.match(r"^(test_[A-Za-z0-9_]+|<lambda>) (.*)$", line)
        if entry:
            finish_test()
            pending, fragments = entry.group(1), [entry.group(2)]
        elif pending is not None:
            fragments.append(line)
        elif line.strip():
            raise InvalidEvaluation("native_output_without_active_test")
        if close:
            finish_test()
            require(modules[module]["declared"] == modules[module]["observed"],
                    "native_module_count_mismatch")
            module = None
    require(module is None and pending is None, "native_unfinished_module")
    observed = Counter(status for _, status in records)
    require(all(observed[key] == count for key, count in counts.items()), "native_summary_count_mismatch")
    require(counts["error"] == 0, "native_test_exception_inconclusive")
    by_id = {}
    for identity, status in records:
        by_id.setdefault(identity, []).append(status)
    require(all(len(by_id.get(identity, [])) == 1 for identity in reserved),
            "reserved_test_missing_or_duplicate")
    statuses = {identity: by_id[identity][0] for identity in reserved}
    require(set(statuses.values()) <= {"pass", "fail"}, "reserved_skip_or_expected_status_inconclusive")
    return {"statuses": statuses, "counts": counts, "modules": modules, "records": records}


def run_native(checkout, label, groups, work):
    reserved = groups["FAIL_TO_PASS"] + groups["PASS_TO_PASS"]
    modules = sorted({identity.split("::")[0] for identity in reserved})
    require(all((checkout / module).is_file() for module in modules), "reserved_module_missing")
    command = [str(PYTHON), "bin/test", "-v", "--no-colors", "--no-subprocess", "--seed", "1729", *modules]
    raw_path = work / (label + "-native.txt")
    metadata = subprocess_record(command, checkout, raw_path)
    aggregate = {"valid": False, "success": None, "runtime_seconds": metadata["elapsed_seconds"]}
    try:
        require(not metadata["timed_out"], "native_timeout")
        require(metadata["returncode"] in (0, 1), "native_abnormal_exit")
        parsed = parse_native(raw_path.read_text(errors="replace"), reserved)
        expected_returncode = int(parsed["counts"]["fail"] > 0 or parsed["counts"]["error"] > 0)
        require(metadata["returncode"] == expected_returncode, "native_exit_summary_mismatch")
        aggregate.update(valid=True, success=all(v == "pass" for v in parsed["statuses"].values()),
                         native_counts=parsed["counts"])
        for key, ids in groups.items():
            statuses = [parsed["statuses"][identity] for identity in ids]
            aggregate[key.lower()] = {"total": len(ids), "passed": statuses.count("pass"),
                                      "failed": statuses.count("fail")}
        metadata["parsed"] = parsed
    except InvalidEvaluation as error:
        aggregate["invalid_reason"] = str(error)
        metadata["invalid_reason"] = str(error)
    dump(work / (label + "-native.json"), metadata)
    return aggregate


def evaluate(report, work):
    require_experiments_enabled()
    lock, case, archive, parquet = verify_locks()
    require(not work.exists(), "native_work_already_exists")
    work.mkdir(parents=True)
    report["selection_lock_sha256"] = sha(EXP / "selection-lock.json")
    report["evaluation_input_lock_sha256"] = sha(EXP / "evaluation-input-lock.json")
    # Runtime validation occurs before any reserved fields are read.
    version = subprocess_record([str(PYTHON), "--version"], ROOT, work / "python-version.txt")
    require(version["returncode"] == 0 and not version["timed_out"]
            and (work / "python-version.txt").read_text().strip() == "Python 3.9.23",
            "wrong_native_python_version")
    groups = read_gold(parquet, case, work)
    pristine = extract_pristine(archive, case["base_commit"], work)
    protected_base = protected_snapshot(pristine)
    dump(work / "provenance.json", {"input_lock": lock, "archive_sha256": sha(archive),
                                    "parquet_sha256": sha(parquet), "python": version,
                                    "evaluator_sha256": sha(Path(__file__))})

    def prepare(label, patch=None):
        checkout = work / label
        shutil.copytree(pristine, checkout)
        if patch is not None:
            apply_patch(checkout, patch, label + "-repair", work)
        require(protected_snapshot(checkout) == protected_base, "repair_changed_tests_or_execution_configuration")
        apply_patch(checkout, work / "test.patch", label + "-tests", work)
        # The native harness is never replaced or instrumented.
        for harness in ("bin/test", "bin/get_sympy.py", "sympy/utilities/runtests.py"):
            require(sha(checkout / harness) == sha(pristine / harness), "native_harness_changed")
        return checkout

    base_checkout = prepare("base")
    groups = normalize_reserved(groups, base_checkout, test_patch_modules(work / "test.patch"))
    dump(work / "reserved-tests-normalized.json", groups)
    reference = run_native(prepare("reference", work / "reference.patch"), "reference", groups, work)
    base = run_native(base_checkout, "base", groups, work)
    report["controls"] = {"reference": reference, "base": base}
    controls_valid = (reference["valid"] and reference["success"] and base["valid"]
                      and base["fail_to_pass"]["failed"] >= 1 and base["pass_to_pass"]["failed"] == 0)
    report["controls_valid"] = bool(controls_valid)
    require(controls_valid, "native_controls_not_validated")
    report["candidates"] = {}
    for candidate in case["candidates"]:
        label = candidate["candidate_id"]
        report["candidates"][label] = run_native(prepare(label, ROOT / candidate["path"]), label, groups, work)
    require(all(item["valid"] for item in report["candidates"].values()), "candidate_evaluation_inconclusive")
    # Check inputs once more before publishing, detecting concurrent changes.
    require(report["evaluation_input_lock_sha256"] == sha(EXP / "evaluation-input-lock.json")
            and report["selection_lock_sha256"] == sha(EXP / "selection-lock.json"), "locks_changed_during_evaluation")
    verify_locks()
    report["status"] = "valid"


def execute_authorized_run(attempt=None):
    """Caller holds the exclusive lock; this invocation owns all new artifacts."""
    work, report_path = attempt_paths(attempt)
    require(not report_path.exists(), "native_report_already_exists")
    require(not work.exists(), "native_work_already_exists")
    started = time.monotonic()
    report = {"label": LABEL, "case_id": CASE, "attempt": attempt or "original",
              "status": "invalid", "controls_valid": False,
              "started_at_utc": datetime.now(timezone.utc).isoformat(), "evaluator_sha256": sha(Path(__file__))}
    try:
        evaluate(report, work)
    except Exception as error:
        # Protected exception text and traceback are never sent to stdout.
        report["invalid_reason"] = str(error) if isinstance(error, InvalidEvaluation) else "evaluator_internal_error"
        if work.exists():
            try:
                dump(work / "evaluator-error.json", {"type": type(error).__name__, "message": str(error),
                                                    "traceback": traceback.format_exc()})
            except Exception:
                # Never let a failed private write print a protected exception chain.
                report["private_error_recording_failed"] = True
    report["runtime_seconds"] = round(time.monotonic() - started, 3)
    dump(report_path, report)
    print(json.dumps(report, indent=2))
    return 0 if report["status"] == "valid" else 2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--authorized-after-lock", action="store_true",
                        help="Explicitly acknowledge authorization after experiment 003 selections were locked.")
    parser.add_argument("--attempt", choices=("attempt2", "attempt3"),
                        help="Use a separately authorized compatibility attempt without overwriting earlier evidence.")
    args = parser.parse_args()
    if not args.authorized_after_lock:
        parser.error("Gold access requires --authorized-after-lock after explicit evaluator authorization.")
    try:
        require_experiments_enabled()
    except Exception:
        parser.error("Experimentation is disabled or RUN_STATUS.json is invalid; later explicit authorization is required.")
    with exclusive_run():
        return execute_authorized_run(args.attempt)


if __name__ == "__main__":
    try:
        code = main()
    except Exception as error:
        reason = str(error) if isinstance(error, InvalidEvaluation) else "evaluator_setup_or_report_error"
        print(json.dumps({"label": LABEL, "status": "invalid", "invalid_reason": reason}))
        code = 2
    raise SystemExit(code)
