"""Post-lock native Requests diagnostic; never an official Docker verdict.

All gold identities, patches, commands, XML, and raw output remain private.
The primary diagnostic runs every reserved fail-to-pass/pass-to-pass identity.
A preregistered secondary runs fail-to-pass identities alone if the primary is
inconclusive. It never replaces the primary or establishes full repair success.
"""

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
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
import xml.etree.ElementTree as ET

if __package__:
    from . import evaluate_native as common
else:
    import evaluate_native as common


ROOT = common.ROOT
EXP = ROOT / "experiments/004-midterm-pilot"
PRIVATE = ROOT / "data/evaluator_only/native-work/004requests"
PYTHON = ROOT / ".venv-native-requests/bin/python"
CASES = ("psf__requests-5414", "psf__requests-6028")
PROTOCOL = EXP / "native-requests-evaluator-protocol.json"
REQUIREMENTS = EXP / "requirements_native_requests.txt"
TIMEOUT = 120
LABEL = "native Requests diagnostic, not official SWE-bench Docker reproduction"
SECONDARY_LABEL = "secondary fail-to-pass-only diagnostic; regression completeness unknown"
require = common.require
InvalidEvaluation = common.InvalidEvaluation
sha = common.sha
load = common.load
dump = common.dump


def paths(case_id, attempt):
    require(case_id in CASES and attempt in ("attempt1", "attempt2"), "invalid_evaluation_attempt")
    return PRIVATE / case_id / attempt, EXP / "artifacts" / case_id / ("native-evaluation-" + attempt + ".json")


@contextmanager
def exclusive_run(case_id):
    PRIVATE.mkdir(parents=True, exist_ok=True)
    lock = PRIVATE / (case_id + ".running")
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        raise InvalidEvaluation("native_evaluator_already_running") from None
    try:
        yield
    finally:
        os.close(fd)
        lock.unlink()


def verify_generation_freeze(case_id, freeze_path, locked_files):
    freeze = load(freeze_path)
    require(freeze.get("case_id", freeze.get("case")) == case_id, "wrong_generation_freeze_case")
    frozen_files = freeze.get("files", freeze.get("artifacts_sha256"))
    common.check_hashes(frozen_files)
    generation_protocol = freeze_path.parent / "protocol-freeze.json"
    protocol_relative = str(generation_protocol.relative_to(ROOT))
    require(protocol_relative in frozen_files or protocol_relative in locked_files,
            "generation_protocol_not_bound_by_lock")
    common.check_hashes(load(generation_protocol).get("source_files"))


def verify_locks(case_id):
    """Check all public/generated inputs before opening any reserved fields."""
    common.require_experiments_enabled()
    artifact = EXP / "artifacts" / case_id
    lock_path = artifact / "evaluation-input-lock.json"
    selection_path = artifact / "selection-lock.json"
    results_path = artifact / "results.json"
    freeze_path = EXP / "generation" / case_id / "generation-freeze.json"
    require(lock_path.is_file() and selection_path.is_file(), "selection_locks_missing")
    require(not lock_path.is_symlink() and not selection_path.is_symlink(), "selection_lock_is_symlink")
    lock = load(lock_path)
    require(lock.get("case_id") == case_id, "wrong_locked_case")
    files = lock.get("files")
    common.check_hashes(files)
    required_paths = [results_path, selection_path, freeze_path,
                      ROOT / "data/public" / case_id / "issue.json",
                      ROOT / "data/public" / case_id / "candidate_order.json",
                      ROOT / "sources/manifest_midterm_requests.json",
                      EXP / "screening_midterm_requests.json",
                      EXP / "requirements_midterm_requests.txt", REQUIREMENTS, PROTOCOL]
    require({str(path.relative_to(ROOT)) for path in required_paths} <= set(files),
            "incomplete_evaluation_input_lock")
    protocol = load(PROTOCOL)
    require(protocol.get("evaluator_sha256") == sha(Path(__file__))
            and protocol.get("common_helpers_sha256") == sha(ROOT / "scripts/evaluate_native.py")
            and protocol.get("timeout_seconds") == TIMEOUT
            and protocol.get("secondary_trigger") == "primary_infrastructure_inconclusive", "evaluator_protocol_changed")
    selection = load(selection_path)
    require(selection.get("results_sha256") == sha(results_path)
            and selection.get("selection_code_sha256") == sha(ROOT / "scripts/selection.py"),
            "invalid_selection_lock")
    verify_generation_freeze(case_id, freeze_path, files)
    result = load(results_path)
    require(result.get("case_id") == case_id, "wrong_selection_result_case")
    selections = {"baseline": result["baseline"]["selected_candidate"]}
    selections.update({arm: result["arms"][arm]["selected_candidate"] for arm in ("ordinary", "difference")})
    require(lock.get("selections") == selections, "locked_selections_mismatch")
    candidates = load(ROOT / "data/public" / case_id / "candidate_order.json")
    require(lock.get("candidates") == candidates, "locked_candidates_mismatch")
    ids = [item["candidate_id"] for item in candidates]
    require(len(ids) == 2 and len(set(ids)) == 2 and set(selections.values()) <= set(ids),
            "invalid_candidate_pool")
    for arm in (result["baseline"], result["arms"]["ordinary"], result["arms"]["difference"]):
        require(arm.get("candidate_order") == ids and not arm.get("infrastructure_errors"),
                "incomplete_or_changed_selection")
    matches = [item for item in load(EXP / "screening_midterm_requests.json") if item["instance_id"] == case_id]
    require(len(matches) == 1 and matches[0].get("status") == "eligible_native", "case_not_eligible")
    case = matches[0]
    require(case["base_commit"] == lock.get("base_commit"), "locked_base_mismatch")
    require([{key: item[key] for key in ("candidate_id", "sha256", "path")} for item in case["candidates"]]
            == candidates, "screening_candidates_changed")
    issue = load(ROOT / "data/public" / case_id / "issue.json")
    require(issue["base_commit"] == case["base_commit"] and issue["repo"] == "psf/requests",
            "public_case_provenance_mismatch")
    for candidate in candidates:
        require(candidate["candidate_id"] == candidate["sha256"][:12]
                and files.get(candidate["path"]) == candidate["sha256"], "candidate_not_bound_by_lock")
    entry = case["archive"]
    require(files.get(entry["path"]) == entry["sha256"] and entry["url"] ==
            "https://codeload.github.com/psf/requests/tar.gz/" + case["base_commit"],
            "base_archive_not_bound_by_lock")
    archive = common.check_download(entry)
    source = load(ROOT / "sources/manifest_midterm_requests.json")
    require(source.get("dataset_revision") == "c104f840cc67f8b6eec6f759ebc8b2693d585d4a",
            "source_revision_mismatch")
    downloads = {item["path"]: item for item in source["downloads"]}
    entry = downloads["data/evaluator_only/swe-bench-verified-midterm.parquet"]
    require(entry["url"] == "https://huggingface.co/datasets/princeton-nlp/SWE-bench_Verified/resolve/"
            + source["dataset_revision"] + "/data/test-00000-of-00001.parquet", "dataset_url_mismatch")
    parquet = common.check_download(entry)  # Byte hashes only before this function returns.
    return lock, case, candidates, selections, archive, parquet


def node_identity(value):
    require(isinstance(value, str) and "::" in value and not re.search(r"[\x00-\x1f]", value),
            "unsupported_reserved_test_identity")
    module, *tests = value.split("::")
    require(re.fullmatch(r"[A-Za-z0-9_./-]+\.py", module) is not None
            and not module.startswith(("/", "-")) and ".." not in PurePosixPath(module).parts
            and str(PurePosixPath(module)) == module and all(tests), "invalid_reserved_test_path")
    return value


def read_gold(parquet, case_id, base_commit, work):
    import pyarrow.parquet as pq
    rows = pq.read_table(parquet, columns=["instance_id", "repo", "base_commit", "patch", "test_patch",
                                          "FAIL_TO_PASS", "PASS_TO_PASS"],
                         filters=[("instance_id", "=", case_id)]).to_pylist()
    require(len(rows) == 1, "reserved_case_not_unique")
    row = rows[0]
    require(row["repo"] == "psf/requests" and row["base_commit"] == base_commit,
            "reserved_case_provenance_mismatch")
    groups = {}
    for field in ("FAIL_TO_PASS", "PASS_TO_PASS"):
        values = json.loads(row[field]) if isinstance(row[field], str) else row[field]
        require(isinstance(values, list), "invalid_reserved_test_list")
        groups[field] = [node_identity(value) for value in values]
    identities = groups["FAIL_TO_PASS"] + groups["PASS_TO_PASS"]
    require(bool(groups["FAIL_TO_PASS"]) and len(set(identities)) == len(identities),
            "empty_or_duplicate_reserved_tests")
    for field, filename in (("patch", "reference.patch"), ("test_patch", "test.patch")):
        require(isinstance(row[field], str) and bool(row[field].strip()), "reserved_patch_missing")
        (work / filename).write_text(row[field])
    dump(work / "reserved-tests.json", groups)
    return groups


def extract_pristine(archive, commit, work):
    expected = "requests-" + commit
    destination = work / "archive"
    destination.mkdir()
    with tarfile.open(archive) as handle:
        members = handle.getmembers()
        require(sum(member.size for member in members) <= 300_000_000, "archive_size_limit")
        seen = set()
        for member in members:
            name = member.name.rstrip("/")
            parts = PurePosixPath(name).parts
            require(bool(parts) and parts[0] == expected and not name.startswith("/")
                    and ".." not in parts and str(PurePosixPath(name)) == name and name not in seen
                    and (member.isfile() or member.isdir()), "unsafe_archive_entry")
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


def record(command, checkout, output):
    # Environment variables containing credentials are not forwarded to repairs.
    env = {key: value for key, value in os.environ.items()
           if key in {"PATH", "HOME", "TMPDIR", "LANG", "LC_ALL", "SSL_CERT_FILE", "SSL_CERT_DIR"}}
    env.update(PYTHONPATH=str(checkout), PYTHONHASHSEED="0", PYTHONNOUSERSITE="1",
               PYTHONDONTWRITEBYTECODE="1", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
               PIP_NO_CACHE_DIR="1", PIP_DISABLE_PIP_VERSION_CHECK="1")
    start = time.monotonic()
    process = None
    timed_out = False
    old_sigterm = signal.getsignal(signal.SIGTERM)
    def terminated(signum, frame):
        raise InvalidEvaluation("evaluator_terminated")
    signal.signal(signal.SIGTERM, terminated)
    try:
        with output.open("x") as stream:
            process = subprocess.Popen(command, cwd=checkout, stdout=stream, stderr=subprocess.STDOUT,
                                       env=env, start_new_session=True)
            try:
                returncode = process.wait(timeout=TIMEOUT)
            except subprocess.TimeoutExpired:
                timed_out = True
                os.killpg(process.pid, signal.SIGKILL)
                returncode = process.wait()
    finally:
        if process is not None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
        signal.signal(signal.SIGTERM, old_sigterm)
    return {"command": command, "cwd": str(checkout), "returncode": returncode, "timed_out": timed_out,
            "elapsed_seconds": round(time.monotonic() - start, 3), "output_sha256": sha(output)}


def xml_identity(element):
    module = element.get("file", "")
    class_name = element.get("classname", "")
    prefix = module[:-3].replace("/", ".") if module.endswith(".py") else ""
    require(bool(prefix) and (class_name == prefix or class_name.startswith(prefix + ".")),
            "native_xml_identity_unparseable")
    classes = class_name[len(prefix):].lstrip(".")
    value = module + "::" + ((classes.replace(".", "::") + "::") if classes else "") + element.get("name", "")
    return node_identity(value)


def parse_junit(path, reserved):
    root = ET.parse(path).getroot()
    suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
    require(bool(suites), "native_xml_suite_missing")
    cases = [element for suite in suites for element in suite.findall("testcase")]
    declared = {key: sum(int(suite.get(key, 0)) for suite in suites)
                for key in ("tests", "failures", "errors", "skipped")}
    require(declared["tests"] == len(cases), "native_xml_count_mismatch")
    observed = {}
    counts = {"pass": 0, "fail": 0, "error": 0, "skip": 0}
    for element in cases:
        failure = element.find("failure")
        if failure is not None:
            # Pytest encodes call-stage infrastructure exceptions as failures.
            # Keep those inconclusive rather than grading a repair against them.
            detail = " ".join(failure.attrib.values()) + "\n" + (failure.text or "")
            require(not re.search(r"(?:ModuleNotFoundError|ImportError|PermissionError|FileNotFoundError|"
                                  r"ConnectionRefusedError|ConnectionError|ConnectTimeout|ReadTimeout|"
                                  r"TimeoutError|SSLError|socket\.gaierror):", detail),
                    "native_environment_failure_inconclusive")
        status = "error" if element.find("error") is not None else "fail" if element.find("failure") is not None else "skip" if element.find("skipped") is not None else "pass"
        counts[status] += 1
        identity = xml_identity(element)
        observed.setdefault(identity, []).append(status)
    require(counts["fail"] == declared["failures"] and counts["error"] == declared["errors"]
            and counts["skip"] == declared["skipped"], "native_xml_count_mismatch")
    require(counts["error"] == 0, "native_test_exception_inconclusive")
    require(all(len(observed.get(identity, [])) == 1 for identity in reserved)
            and set(observed) == set(reserved), "reserved_test_missing_duplicate_or_extra")
    statuses = {identity: observed[identity][0] for identity in reserved}
    require(set(statuses.values()) <= {"pass", "fail"}, "reserved_skip_or_expected_status_inconclusive")
    return {"statuses": statuses, "counts": counts}


def run_pytest(checkout, label, groups, work):
    reserved = groups["FAIL_TO_PASS"] + groups["PASS_TO_PASS"]
    xml = work / (label + ".xml")
    command = [str(PYTHON), "-m", "pytest", "-q", "-rX", "-p", "no:cacheprovider", "-p", "pytest_httpbin.plugin",
               "-p", "pytest_mock", "-o", "junit_family=xunit1", "--junitxml=" + str(xml), *reserved]
    metadata = record(command, checkout, work / (label + ".txt"))
    aggregate = {"valid": False, "success": None, "runtime_seconds": metadata["elapsed_seconds"]}
    try:
        require(not metadata["timed_out"], "native_timeout")
        require(metadata["returncode"] in (0, 1), "native_abnormal_or_collection_exit")
        require("XPASS" not in (work / (label + ".txt")).read_text(errors="replace"),
                "reserved_expected_status_inconclusive")
        require(xml.is_file(), "native_xml_missing")
        parsed = parse_junit(xml, reserved)
        require(metadata["returncode"] == int(parsed["counts"]["fail"] > 0), "native_exit_summary_mismatch")
        aggregate.update(valid=True, success=all(value == "pass" for value in parsed["statuses"].values()),
                         native_counts=parsed["counts"])
        for field, identities in groups.items():
            statuses = [parsed["statuses"][identity] for identity in identities]
            aggregate[field.lower()] = {"total": len(identities), "passed": statuses.count("pass"),
                                        "failed": statuses.count("fail")}
        metadata["parsed"] = parsed
    except InvalidEvaluation as error:
        aggregate["invalid_reason"] = str(error)
        metadata["invalid_reason"] = str(error)
    except (ET.ParseError, ValueError, OSError):
        aggregate["invalid_reason"] = metadata["invalid_reason"] = "native_xml_unparseable"
    metadata["xml_sha256"] = sha(xml) if xml.exists() else None
    dump(work / (label + ".json"), metadata)
    return aggregate


def library_snapshot(checkout):
    snapshot = {}
    for path in (checkout / "requests").rglob("*"):
        require(not path.is_symlink(), "symlink_in_prepared_checkout")
        if path.is_file():
            snapshot[str(path.relative_to(checkout))] = (sha(path), path.stat().st_mode & 0o777)
    require(bool(snapshot), "requests_library_missing")
    return snapshot


def evaluate_scope(scope, groups, pristine, candidates, selections, work):
    directory = work / scope
    directory.mkdir()
    protected = common.protected_snapshot(pristine)
    harness = [path for path in ("tests/conftest.py", "pytest.ini", "setup.py", "setup.cfg", "tox.ini", "requirements-dev.txt")
               if (pristine / path).is_file()]
    def prepare(label, patch=None):
        checkout = directory / label
        shutil.copytree(pristine, checkout)
        if patch is not None:
            common.apply_patch(checkout, patch, label + "-repair", directory)
        require(common.protected_snapshot(checkout) == protected, "repair_changed_tests_or_execution_configuration")
        source = library_snapshot(checkout)
        common.apply_patch(checkout, work / "test.patch", label + "-tests", directory)
        require(library_snapshot(checkout) == source, "reserved_test_patch_changed_library")
        require(all(sha(checkout / path) == sha(pristine / path) for path in harness), "native_harness_changed")
        return checkout
    reference = run_pytest(prepare("reference", work / "reference.patch"), "reference", groups, directory)
    base = run_pytest(prepare("base"), "base", groups, directory)
    valid_controls = (reference["valid"] and reference["success"] and base["valid"]
                      and base["fail_to_pass"]["failed"] >= 1 and base["pass_to_pass"]["failed"] == 0)
    result = {"status": "inconclusive", "controls_valid": bool(valid_controls),
              "controls": {"reference": reference, "base": base}, "candidates": {}}
    if not valid_controls:
        result["invalid_reason"] = "native_controls_not_validated"
        return result
    for candidate in candidates:
        label = candidate["candidate_id"]
        result["candidates"][label] = run_pytest(prepare(label, ROOT / candidate["path"]), label, groups, directory)
    if not all(item["valid"] for item in result["candidates"].values()):
        result["invalid_reason"] = "candidate_evaluation_inconclusive"
        return result
    result["status"] = "valid"
    result["selected_success"] = {arm: result["candidates"][candidate]["success"] for arm, candidate in selections.items()}
    return result


def should_run_secondary(primary):
    """An assertion-only control mismatch cannot activate a weaker outcome."""
    trees = list(primary.get("controls", {}).values()) + list(primary.get("candidates", {}).values())
    return primary.get("status") != "valid" and any(not tree.get("valid", False) for tree in trees)


def evaluate(case_id, report, work):
    lock, case, candidates, selections, archive, parquet = verify_locks(case_id)
    work.mkdir(parents=True)
    artifact = EXP / "artifacts" / case_id
    report["selection_lock_sha256"] = sha(artifact / "selection-lock.json")
    report["evaluation_input_lock_sha256"] = sha(artifact / "evaluation-input-lock.json")
    version = record([str(PYTHON), "--version"], ROOT, work / "python-version.txt")
    require(version["returncode"] == 0 and (work / "python-version.txt").read_text().strip() == "Python 3.9.23",
            "wrong_native_python_version")
    packages = record([str(PYTHON), "-m", "pip", "freeze", "--disable-pip-version-check"], ROOT, work / "packages.txt")
    require(packages["returncode"] == 0 and set((work / "packages.txt").read_text().splitlines()) == set(REQUIREMENTS.read_text().splitlines()),
            "native_environment_changed")
    groups = read_gold(parquet, case_id, case["base_commit"], work)
    pristine = extract_pristine(archive, case["base_commit"], work)
    dump(work / "provenance.json", {"input_lock": lock, "evaluator_sha256": report["evaluator_sha256"],
                                    "parquet_sha256": sha(parquet), "archive_sha256": sha(archive)})
    report["primary"] = evaluate_scope("primary", groups, pristine, candidates, selections, work)
    if should_run_secondary(report["primary"]):
        secondary_groups = {"FAIL_TO_PASS": groups["FAIL_TO_PASS"], "PASS_TO_PASS": []}
        report["secondary"] = evaluate_scope("secondary", secondary_groups, pristine, candidates, selections, work)
        report["secondary"]["label"] = SECONDARY_LABEL
    else:
        report["secondary"] = {"status": "not_run", "reason": "primary_has_no_infrastructure_error", "label": SECONDARY_LABEL}
    require(report["selection_lock_sha256"] == sha(artifact / "selection-lock.json")
            and report["evaluation_input_lock_sha256"] == sha(artifact / "evaluation-input-lock.json"),
            "locks_changed_during_evaluation")
    verify_locks(case_id)
    report["status"] = report["primary"]["status"]


def execute(case_id, attempt):
    work, report_path = paths(case_id, attempt)
    require(not work.exists() and not report_path.exists(), "evaluation_attempt_already_exists")
    started = time.monotonic()
    report = {"label": LABEL, "case_id": case_id, "attempt": attempt, "status": "invalid",
              "started_at_utc": datetime.now(timezone.utc).isoformat(), "evaluator_sha256": sha(Path(__file__))}
    try:
        evaluate(case_id, report, work)
    except Exception as error:
        report["invalid_reason"] = str(error) if isinstance(error, InvalidEvaluation) else "evaluator_internal_error"
        if work.exists():
            try:
                dump(work / "evaluator-error.json", {"type": type(error).__name__, "message": str(error),
                                                     "traceback": traceback.format_exc()})
            except Exception:
                report["private_error_recording_failed"] = True
    report["runtime_seconds"] = round(time.monotonic() - started, 3)
    dump(report_path, report)
    print(json.dumps(report, indent=2), flush=True)
    return 0 if report["status"] == "valid" else 2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case_id", choices=CASES)
    parser.add_argument("--authorized-after-lock", action="store_true")
    parser.add_argument("--attempt", choices=("attempt1", "attempt2"), default="attempt1")
    args = parser.parse_args()
    if not args.authorized_after_lock:
        parser.error("Reserved access requires explicit post-lock authorization.")
    common.require_experiments_enabled()
    with exclusive_run(args.case_id):
        return execute(args.case_id, args.attempt)


if __name__ == "__main__":
    try:
        code = main()
    except Exception as error:
        reason = str(error) if isinstance(error, InvalidEvaluation) else "evaluator_setup_or_report_error"
        print(json.dumps({"label": LABEL, "status": "invalid", "invalid_reason": reason}))
        code = 2
    raise SystemExit(code)
