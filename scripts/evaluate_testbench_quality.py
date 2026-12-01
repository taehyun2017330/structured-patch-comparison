"""Post-lock reference validation of admitted generated functions only.

This is evaluation after selections are immutable, not generation feedback and
not official SWT-Bench reproduction. All reference-process output is private.
"""

import argparse
import ast
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import time
import traceback

if __package__:
    from . import evaluate_native as sympy_evaluator
    from . import evaluate_midterm_requests as requests_evaluator
    from . import run_python_artifact as sympy_runner
    from . import run_midterm_tests as requests_runner
else:
    import evaluate_native as sympy_evaluator
    import evaluate_midterm_requests as requests_evaluator
    import run_python_artifact as sympy_runner
    import run_midterm_tests as requests_runner

ROOT = sympy_evaluator.ROOT
EXP = ROOT / "experiments/004-midterm-pilot"
PRIVATE = ROOT / "data/evaluator_only/native-work/004-testbench-quality"
PROTOCOL = EXP / "testbench-quality-protocol.json"
REPORT = EXP / "testbench-quality.json"
LABEL = "post-lock reference-validation of generated tests; not official SWT-Bench reproduction"
EXPECTED = {"sympy__sympy-11400": {"ordinary": 4, "difference": 4},
            "psf__requests-5414": {"ordinary": 1, "difference": 0},
            "psf__requests-6028": {"ordinary": 2, "difference": 2}}
require = sympy_evaluator.require
sha = sympy_evaluator.sha
load = sympy_evaluator.load
dump = sympy_evaluator.dump


def relative(path):
    return str(path.relative_to(ROOT))


def stable(states):
    return states[0] if len(states) == 2 and states[0] == states[1] and states[0] in ("pass", "fail") else "error"


def admitted_tests(arm):
    admitted = [item for item in arm["raw_tests"] if item["validity"]["status"] == "valid"]
    require({item["test_id"] for item in admitted} == {item["test_id"] for item in arm["admitted_tests"]},
            "admission_record_mismatch")
    require(all(item["validity"].get("independent_of_outcomes") is True for item in admitted),
            "admission_not_independent")
    return admitted


def source_digest(checkout, package):
    """Hash implementation bytes without exporting protected source or test IDs."""
    files = {}
    for path in (checkout / package).rglob("*.py"):
        relative_path = path.relative_to(checkout)
        if {"tests", "test", "testing"} & set(relative_path.parts) or path.name.startswith("test_"):
            continue
        require(not path.is_symlink(), "reference_source_symlink")
        files[str(relative_path)] = sha(path)
    require(bool(files), "reference_source_missing")
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()


def build_plan():
    """No reserved fields or raw reference output are opened here."""
    sympy_evaluator.verify_locks()
    for case_id in requests_evaluator.CASES:
        requests_evaluator.verify_locks(case_id)
    files = {}
    cases = []
    for case_id, expected in EXPECTED.items():
        is_sympy = case_id.startswith("sympy")
        destination = sympy_evaluator.EXP if is_sympy else EXP / "artifacts" / case_id
        generation = destination if is_sympy else EXP / "generation" / case_id
        results_path = destination / "results.json"
        result = load(results_path)
        for filename in ("results.json", "selection-lock.json", "evaluation-input-lock.json"):
            path = destination / filename
            files[relative(path)] = sha(path)
        freeze_path = generation / "generation-freeze.json"
        files[relative(freeze_path)] = sha(freeze_path)
        if is_sympy:
            reference = sympy_evaluator.attempt_paths("attempt2")[0] / "reference"
            native_report = sympy_evaluator.attempt_paths("attempt2")[1]
            native = load(native_report)
            require(native.get("status") == "valid" and native.get("controls_valid") is True,
                    "reference_control_not_validated")
        else:
            work, native_report = requests_evaluator.paths(case_id, "attempt1")
            reference = work / "secondary/reference"
            native = load(native_report)
            require(native.get("secondary", {}).get("status") == "valid"
                    and native["secondary"].get("controls_valid") is True,
                    "reference_control_not_validated")
        files[relative(native_report)] = sha(native_report)
        require(reference.is_dir(), "reference_checkout_missing")
        case = {"case_id": case_id, "reference_checkout": relative(reference),
                "reference_source_sha256": source_digest(reference, "sympy" if is_sympy else "requests"),
                "interpreter": relative(sympy_runner.ROOT / ".venv-sympy/bin/python") if is_sympy else relative(requests_runner.PYTHON),
                "runner": "scripts/run_python_artifact.py" if is_sympy else "scripts/run_midterm_tests.py", "arms": {}}
        for arm, count in expected.items():
            admitted = admitted_tests(result["arms"][arm])
            require(len(admitted) == count, "unexpected_admitted_function_count")
            artifact = generation / arm / "final_tests.py"
            files[relative(artifact)] = sha(artifact)
            available_names = {node.name for node in ast.parse(artifact.read_text()).body if isinstance(node, ast.FunctionDef)}
            require({item["test_id"] for item in admitted} <= available_names, "admitted_function_missing")
            entries = []
            for item in admitted:
                function = item["test_id"]
                if is_sympy:
                    records = []
                    for repeat in (1, 2):
                        path = generation / arm / "artifacts" / f"{function}-base-r{repeat}.json"
                        files[relative(path)] = sha(path)
                        record = load(path)
                        require(record.get("function") == function and record.get("artifact_sha256") == sha(artifact),
                                "base_execution_provenance_mismatch")
                        records.append(record["result"]["status"])
                    base_state = stable(records)
                else:
                    base_state = item.get("base_outcome")
                    require(base_state in ("pass", "fail", "error"), "base_outcome_missing")
                entries.append({"function": function, "base_state": base_state})
            case["arms"][arm] = {"artifact": relative(artifact), "functions": entries}
        cases.append(case)
    for filename in ("scripts/run_python_artifact.py", "scripts/run_midterm_tests.py",
                     "scripts/evaluate_native.py", "scripts/evaluate_midterm_requests.py"):
        files[filename] = sha(ROOT / filename)
    require(sum(len(arm["functions"]) for case in cases for arm in case["arms"].values()) == 13,
            "unexpected_total_function_count")
    return {"cases": cases, "files": files}


def prepare():
    require(not PROTOCOL.exists() and not REPORT.exists() and not PRIVATE.exists(), "quality_attempt_already_exists")
    plan = build_plan()
    protocol = {"label": LABEL, "frozen_at_utc": datetime.now(timezone.utc).isoformat(),
                "evaluator_sha256": sha(Path(__file__)), "repeats": 2, "timeout_seconds": 120,
                "maximum_functions": 13, "maximum_processes": 26,
                "admitted_only": True, "base_execution": "reuse immutable prior records; do not rerun",
                "interpretation": "reference acceptance and base-fail/reference-pass counts; no selection retuning",
                "network_policy": "reuse exact original wrappers: Requests socket guard; SymPy original C-test semantics",
                "process_mount_isolation_enforced": False, **plan}
    dump(PROTOCOL, protocol)
    print(json.dumps({"prepared": True, "protocol": relative(PROTOCOL), "protocol_sha256": sha(PROTOCOL),
                      "evaluator_sha256": protocol["evaluator_sha256"], "maximum_processes": 26}))


def verify_protocol(protocol):
    require(protocol.get("evaluator_sha256") == sha(Path(__file__)) and protocol.get("repeats") == 2
            and protocol.get("maximum_functions") == 13 and protocol.get("maximum_processes") == 26,
            "quality_protocol_changed")
    sympy_evaluator.check_hashes(protocol["files"])
    require(build_plan() == {key: protocol[key] for key in ("cases", "files")}, "quality_plan_changed")


def execute():
    require(PROTOCOL.is_file() and not REPORT.exists() and not PRIVATE.exists(), "quality_attempt_already_exists")
    protocol = load(PROTOCOL)
    verify_protocol(protocol)
    PRIVATE.mkdir(parents=True)
    started = time.monotonic()
    report = {"label": LABEL, "status": "invalid", "protocol_sha256": sha(PROTOCOL),
              "evaluator_sha256": sha(Path(__file__)), "cases": [], "processes": 0}
    try:
        for case in protocol["cases"]:
            is_sympy = case["case_id"].startswith("sympy")
            checkout = ROOT / case["reference_checkout"]
            summary = {"case_id": case["case_id"], "arms": {}}
            for arm, data in case["arms"].items():
                counts = {"functions": len(data["functions"]), "reference_pass": 0, "reference_fail": 0,
                          "reference_error": 0, "base_fail_reference_pass": 0, "function_outcomes": []}
                for function in data["functions"]:
                    records = []
                    for repeat in (1, 2):
                        require(report["processes"] < 26, "quality_process_limit")
                        output = PRIVATE / case["case_id"] / arm / f"{function['function']}-r{repeat}"
                        if is_sympy:
                            record = sympy_runner.run_artifact(ROOT / data["artifact"], checkout, output,
                                                              function=function["function"])
                        else:
                            record = requests_runner.run_artifact(ROOT / data["artifact"], function["function"],
                                                                 checkout, output, timeout=120,
                                                                 context={"evaluation": "postlock_reference_validation", "repeat": repeat})
                        report["processes"] += 1
                        records.append(record["result"]["status"])
                    state = stable(records)
                    counts["reference_" + state] += 1
                    counts["base_fail_reference_pass"] += int(function["base_state"] == "fail" and state == "pass")
                    counts["function_outcomes"].append({"function": function["function"],
                        "base_state": function["base_state"], "reference_state": state,
                        "repeats_agree": len(set(records)) == 1})
                summary["arms"][arm] = counts
            report["cases"].append(summary)
        verify_protocol(protocol)
        report["status"] = "complete"
    except Exception as error:
        report["invalid_reason"] = str(error) if isinstance(error, sympy_evaluator.InvalidEvaluation) else "quality_evaluator_internal_error"
        dump(PRIVATE / "evaluator-error.json", {"type": type(error).__name__, "message": str(error),
                                                "traceback": traceback.format_exc()})
    report["runtime_seconds"] = round(time.monotonic() - started, 3)
    dump(REPORT, report)
    print(json.dumps(report, indent=2), flush=True)
    return 0 if report["status"] == "complete" else 2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare", action="store_true")
    parser.add_argument("--authorized-after-lock", action="store_true")
    args = parser.parse_args()
    sympy_evaluator.require_experiments_enabled()
    if args.prepare:
        prepare()
        return 0
    if not args.authorized_after_lock:
        parser.error("Post-lock reference execution requires explicit authorization.")
    return execute()


if __name__ == "__main__":
    try:
        code = main()
    except Exception as error:
        reason = str(error) if isinstance(error, sympy_evaluator.InvalidEvaluation) else "quality_setup_or_report_error"
        print(json.dumps({"label": LABEL, "status": "invalid", "invalid_reason": reason}))
        code = 2
    raise SystemExit(code)
