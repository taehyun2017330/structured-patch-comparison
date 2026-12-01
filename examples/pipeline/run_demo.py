"""Reproduce two SYNTHETIC four-stage runs using a deterministic fake model.

No live model, benchmark dataset, credentials, or network service is used.
Run from any directory: python3 /path/to/examples/pipeline/run_demo.py --output NEW
"""
import argparse
import copy
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from examples.pipeline.create_demo import create_demo
from repair_pipeline import pipeline
from repair_pipeline.common import file_digest, read_json, tree_digest, write_json
from repair_pipeline.stage4_evaluation import evaluate


def run_demo(output):
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    result = {"classification": "synthetic engineering validation, not model-effectiveness evidence",
              "live_model_calls": 0, "new_benchmark_cases": 0, "cases": [],
              "session_inference_cost": "unavailable", "new_external_model_api_cloud_spend_usd": 0}
    try:
        fixture = create_demo(output / "inputs")
        protocol = pipeline.protocol_from(fixture["protocol_file"])
        for item in fixture["cases"]:
            case = pipeline.load_case(item["case_file"])
            run_path = output / "runs" / case["case_id"]
            summary = pipeline.run(case, protocol, fixture["provider"], run_path, allow_command=True)
            selection_path = run_path / "stage3" / "selection.json"
            manifest = read_json(run_path / "stage1" / "manifest.json")
            plan = copy.deepcopy(item["evaluation_plan"])
            plan.update(selection_sha256=file_digest(selection_path),
                        checkouts={**pipeline.checkouts(manifest), "reference": item["reference_dir"]},
                        reference_sha256=tree_digest(item["reference_dir"]),
                        evaluation_sha256=tree_digest(item["evaluation_dir"]))
            write_json(output / "evaluation-plans" / (case["case_id"] + ".json"), plan)
            evaluation_path = output / "evaluation" / case["case_id"]
            report = evaluate(selection_path, plan, evaluation_path)
            row = {"case_id": case["case_id"], "simulation_only": True,
                   "pipeline_status": summary["status"], "selection_state": summary["selection"]["state"],
                   "selected": summary["selection"]["selected"],
                   "changed_recommendation": summary["selection"]["changed_recommendation"],
                   "generation_model_adapter_calls": summary["model_accounting"]["calls"],
                   "generated_test_processes": summary["generated_test_processes"],
                   "controls_valid": report["controls_valid"], "selection_success": report["selection_success"],
                   "pool_contains_successful_candidate": report["pool_contains_successful_candidate"],
                   "run_integrity": pipeline.verify(run_path), "run": str(run_path),
                   "evaluation": str(evaluation_path)}
            row["engineering_pass"] = (summary["status"] == "complete" and
                                       row["selection_state"] == "unique_survivor" and
                                       row["controls_valid"] is True and row["selection_success"] is True)
            result["cases"].append(row)
        result["passed"] = len(result["cases"]) == 2 and all(x["engineering_pass"] for x in result["cases"])
    except Exception as error:
        result["passed"] = False
        result["error"] = type(error).__name__ + ": " + str(error)
        raise
    finally:
        write_json(output / "demo-results.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="New directory for inputs, raw records and summaries")
    result = run_demo(parser.parse_args().output)
    print(json.dumps(result, indent=2))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
