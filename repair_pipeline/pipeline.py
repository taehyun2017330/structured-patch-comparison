"""Four-stage orchestration and independently rerunnable stage boundaries."""
import copy
import json
from pathlib import Path
import sys

from .common import digest, file_digest, read_json, tree_digest, tree_files, write_json
from .providers import CommandProvider
from .stage1_candidates import prepare
from .stage2_differences import run as generate
from .stage3_selection import select


DEFAULT_PROTOCOL = {
    "schema_version": 1, "arm": "structured",
    "stage1": {"max_candidates": 10, "pool_size": 2, "repeats": 2, "strategy": "first",
               "max_copy_bytes": 67108864, "max_copy_files": 10000, "max_context_bytes": 100000,
               "max_patch_bytes": 1048576},
    "stage2": {"max_units": 2, "max_revisions": 1, "repeats": 2, "timeout_seconds": 10,
               "max_processes": 24, "max_context_bytes": 100000, "max_output_bytes": 1048576},
    "model_budget": {"max_calls": 12, "max_tokens": 20000, "max_input_bytes": 200000,
                     "max_output_bytes": 40000, "timeout_seconds": 60},
}


def protocol_from(path=None):
    supplied = read_json(path) if path else {}
    if set(supplied) - set(DEFAULT_PROTOCOL):
        raise ValueError("Unknown protocol fields")
    protocol = copy.deepcopy(DEFAULT_PROTOCOL)
    for key, value in supplied.items():
        if isinstance(protocol[key], dict):
            if not isinstance(value, dict):
                raise ValueError("Protocol stage must be an object")
            if set(value) - set(protocol[key]):
                raise ValueError("Unknown configuration fields in " + key)
            protocol[key].update(value)
        else:
            protocol[key] = value
    if protocol["schema_version"] != 1 or protocol["arm"] not in ("structured", "existing_tests_only"):
        raise ValueError("Unsupported protocol version/arm")
    return protocol


def load_case(path):
    path = Path(path).resolve()
    case = read_json(path)
    allowed = {"schema_version", "case_id", "issue", "base_dir", "candidates", "context_files", "python", "available_tests"}
    if set(case) - allowed:
        raise ValueError("Unknown/public-case fields; keep evaluation plans in Stage 4")
    if case.get("schema_version", 1) != 1:
        raise ValueError("Unsupported case version")
    def absolute(value):
        p = Path(value)
        return str((path.parent / p).resolve()) if not p.is_absolute() else str(p.resolve())
    case["base_dir"] = absolute(case["base_dir"])
    case["python"] = case.get("python") or sys.executable
    if not Path(case["python"]).is_absolute():
        raise ValueError("Pin an absolute Python executable")
    for item in case["candidates"]:
        if set(item) != {"patch", "source"}:
            raise ValueError("Candidate input requires only patch and provenance source")
        item["patch"] = absolute(item["patch"])
    return case


def code_fingerprint():
    root = Path(__file__).parent
    result = {}
    for path in sorted(root.rglob("*")):
        if path.is_file() and path.suffix in (".py", ".txt") and "__pycache__" not in path.parts:
            result[path.relative_to(root).as_posix()] = file_digest(path)
    # Stage1 imports the historical text/AST parser; pin that dependency too.
    from scripts import compare_candidates
    result["../scripts/compare_candidates.py"] = file_digest(compare_candidates.__file__)
    return result


def checkouts(manifest):
    return {"base": manifest["base_checkout"], **{x["candidate_id"]: x["checkout"] for x in manifest["candidates"]}}


def prepare_stage(case, output, config):
    manifest = prepare(case, Path(output), config)
    locks = {"manifest_sha256": file_digest(Path(output) / "manifest.json"),
             "checkout_sha256": {label: tree_digest(path) for label, path in checkouts(manifest).items()
                                  if Path(path).is_dir()},
             "code_sha256": code_fingerprint(), "input_case_sha256": digest(case)}
    write_json(Path(output) / "stage1.lock.json", locks)
    return manifest


def verify_stage1(manifest_path):
    manifest_path = Path(manifest_path).resolve()
    lock = read_json(manifest_path.with_name("stage1.lock.json"))
    if file_digest(manifest_path) != lock["manifest_sha256"]:
        raise ValueError("Stage1 manifest changed")
    if lock["code_sha256"] != code_fingerprint():
        raise ValueError("Implementation changed since Stage1; use a new versioned run")
    manifest = read_json(manifest_path)
    for path, expected in manifest.get("available_test_driver_sha256", {}).items():
        if not Path(path).is_file() or file_digest(path) != expected:
            raise ValueError("Available-test driver changed: " + path)
    for label, path in checkouts(manifest).items():
        if tree_digest(path) != lock["checkout_sha256"].get(label):
            raise ValueError("Stage1 checkout changed: " + label)
    for candidate in manifest["candidates"]:
        if file_digest(candidate["patch"]) != candidate["sha256"]:
            raise ValueError("Stage1 patch changed")
    return manifest, lock


def provider_identity(config):
    if config is None:
        return None
    files = {value: file_digest(value) for value in config.get("argv", [])
             if isinstance(value, str) and Path(value).is_absolute() and Path(value).is_file()}
    return {"configuration": config, "direct_command_files_sha256": files}


def generate_stage(manifest_path, output, protocol, provider_config, allow_command=False):
    manifest, first_lock = verify_stage1(manifest_path)
    if manifest["status"] != "ready":
        raise ValueError("Candidate preparation stopped: " + str(manifest["stop_reason"]))
    output = Path(output).resolve()
    if output.exists():
        raise ValueError("Stage2 output must be new")
    # Provider calls are siblings, so even discovery failures retain their packets.
    provider_dir = output.parent / (output.name + "-model-calls")
    original_code = code_fingerprint()
    identity = provider_identity(provider_config)
    if protocol["arm"] == "existing_tests_only":
        output.mkdir(parents=True)
        result = {"stage": "stage2_differences", "status": "skipped_existing_tests_only", "units": [],
                  "process_count": 0, "process_slots_reserved": 0,
                  "model_accounting": {"calls": 0, "reported_tokens": 0, "reported_cost_usd": None}}
        write_json(output / "results.json", result)
    else:
        provider = CommandProvider(provider_config, provider_dir, protocol["model_budget"], allow_command)
        result = generate(manifest, provider, output, protocol["stage2"])
    verify_stage1(manifest_path)  # Generation must not mutate any original/candidate source.
    if original_code != code_fingerprint() or identity != provider_identity(provider_config):
        raise ValueError("Implementation/provider changed during generation")
    stage1_path = str(Path(manifest_path).resolve())
    lock = {"stage1_manifest": stage1_path, "stage1_manifest_sha256": first_lock["manifest_sha256"],
            "stage1_lock_sha256": file_digest(Path(manifest_path).with_name("stage1.lock.json")),
            "protocol": protocol, "provider_identity": identity,
            "code_sha256": code_fingerprint(), "artifacts": tree_files(output),
            "model_calls_dir": str(provider_dir) if provider_dir.exists() else None,
            "model_artifacts": tree_files(provider_dir) if provider_dir.exists() else {},
            "checkout_sha256": first_lock["checkout_sha256"]}
    write_json(output / "stage2.lock.json", lock)
    return result


def selection_stage(stage2_path, output):
    stage2_path = Path(stage2_path).resolve()
    lock = read_json(stage2_path / "stage2.lock.json")
    if lock["code_sha256"] != code_fingerprint():
        raise ValueError("Implementation changed since generation; use a new versioned run")
    files = tree_files(stage2_path)
    files.pop("stage2.lock.json", None)
    if files != lock["artifacts"]:
        raise ValueError("Stage2 artifacts changed")
    if lock["model_calls_dir"] and tree_files(lock["model_calls_dir"]) != lock["model_artifacts"]:
        raise ValueError("Generation packets/responses changed")
    manifest, first_lock = verify_stage1(lock["stage1_manifest"])
    if file_digest(Path(lock["stage1_manifest"]).with_name("stage1.lock.json")) != lock["stage1_lock_sha256"] or first_lock["checkout_sha256"] != lock["checkout_sha256"]:
        raise ValueError("Stage1 source lock changed after generation")
    if first_lock["manifest_sha256"] != lock["stage1_manifest_sha256"]:
        raise ValueError("Stage2 used a different candidate manifest")
    result = read_json(stage2_path / "results.json")
    order = [x["candidate_id"] for x in manifest["candidates"]]
    records = [{key: record[key] for key in ("test_id", "admission", "completed", "outcomes")}
               for record in result["units"]]
    selection = select(order, records)
    protocol = lock["protocol"]
    policy_sha = file_digest(Path(__file__).parent / "stage3_selection" / "selector.py")
    budget = {key: protocol[key] for key in ("stage1", "stage2", "model_budget")}
    common_protocol = {**protocol, "arm": "comparison_arm_excluded_from_common_digest",
                       "input_case_sha256": first_lock["input_case_sha256"],
                       "available_test_driver_sha256": manifest.get("available_test_driver_sha256", {}),
                       "provider_identity": lock["provider_identity"], "implementation": lock["code_sha256"]}
    selection.update({"case_id": manifest["case_id"], "arm": protocol["arm"], "candidate_order": order,
                      "candidate_hashes": {x["candidate_id"]: x["sha256"] for x in manifest["candidates"]},
                      "checkout_sha256": first_lock["checkout_sha256"],
                      "stage2_status": result["status"], "stage2_results_sha256": file_digest(stage2_path / "results.json"),
                      "existing_tests_baseline": order[0],
                      "changed_recommendation": selection["recommendation"] is not None and selection["recommendation"] != order[0],
                      "independent_evaluation": "not_run",
                      "comparability": {"candidate_pool_sha256": digest(order), "generation_budget_sha256": digest(budget),
                                        "selection_policy_sha256": policy_sha, "protocol_sha256": digest(common_protocol)},
                      "implementation_sha256": digest(lock["code_sha256"])})
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    write_json(output / "selection.json", selection)
    write_json(output / "stage3.lock.json", {"selection_sha256": file_digest(output / "selection.json"),
                                             "stage2_lock_sha256": file_digest(stage2_path / "stage2.lock.json")})
    return selection


def run(case, protocol, provider_config, output, allow_command=False):
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    frozen = {"case": case, "protocol": protocol, "provider": provider_config,
              "code_sha256": code_fingerprint(), "base_sha256": tree_digest(case["base_dir"]),
              "patch_sha256": {item["patch"]: file_digest(item["patch"]) for item in case["candidates"]}}
    write_json(output / "protocol-freeze.json", frozen)
    summary = {"case_id": case["case_id"], "status": "stopped", "stages": {},
               "independent_evaluation": "separate_stage4_invocation_required"}
    try:
        first = prepare_stage(case, output / "stage1", protocol["stage1"])
        summary["stages"]["stage1"] = first["status"]
        if first["status"] != "ready":
            summary["reason"] = first["stop_reason"]
            return summary
        second = generate_stage(output / "stage1/manifest.json", output / "stage2", protocol,
                                provider_config, allow_command)
        summary["stages"]["stage2"] = second["status"]
        if frozen["code_sha256"] != code_fingerprint():
            raise ValueError("Implementation changed during run")
        third = selection_stage(output / "stage2", output / "stage3")
        summary["stages"]["stage3"] = third["state"]
        summary["selection"] = third
        summary["model_accounting"] = second["model_accounting"]
        summary["generated_test_processes"] = second["process_count"]
        summary["status"] = "complete" if second["status"] in ("complete", "skipped_existing_tests_only") else "partial"
        return summary
    except Exception as error:
        summary["error"] = type(error).__name__ + ": " + str(error)
        raise
    finally:
        write_json(output / "run-summary.json", summary)
        write_json(output / "integrity.json", {"files": tree_files(output), "meaning": "Integrity, not correctness or authenticated history"})


def verify(output):
    output = Path(output).resolve()
    manifest = read_json(output / "integrity.json")
    files = tree_files(output)
    files.pop("integrity.json", None)
    if files != manifest["files"]:
        raise ValueError("Run artifact integrity mismatch")
    return {"verified": True, "files": len(files), "scope": "Saved run artifact hashes only; no re-execution or correctness judgment"}
