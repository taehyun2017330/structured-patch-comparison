"""Two synthetic four-stage integrations; no model service or benchmark data.

The fixture transport is deterministic software. These tests establish pipeline
engineering behavior, never the effectiveness or correctness of an LLM method.
"""

import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from examples.pipeline.create_demo import create_demo
from repair_pipeline import pipeline
from repair_pipeline.common import file_digest, read_json, tree_digest
from repair_pipeline.stage4_evaluation import evaluate


class PipelineOrchestrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temporary.cleanup)
        cls.root = Path(cls.temporary.name)
        cls.demo = create_demo(cls.root / "inputs")
        cls.protocol = pipeline.protocol_from(cls.demo["protocol_file"])
        cls.runs = []
        for index, fixture in enumerate(cls.demo["cases"]):
            case = pipeline.load_case(fixture["case_file"])
            output = cls.root / ("structured-" + str(index))
            # Generation/selection must finish before the separate evaluator is
            # given either the private fixture or the reference checkout.
            with patch("repair_pipeline.stage4_evaluation.evaluate") as forbidden:
                summary = pipeline.run(case, cls.protocol, cls.demo["provider"], output, allow_command=True)
                if forbidden.called:
                    raise AssertionError("Independent evaluation ran during generation/selection")
            if summary["status"] != "complete":
                raise AssertionError("Synthetic pipeline failed: " + json.dumps(summary))
            manifest = read_json(output / "stage1" / "manifest.json")
            selection_path = output / "stage3" / "selection.json"
            plan = copy.deepcopy(fixture["evaluation_plan"])
            plan.update(selection_sha256=file_digest(selection_path),
                        checkouts={**pipeline.checkouts(manifest), "reference": fixture["reference_dir"]},
                        reference_sha256=tree_digest(fixture["reference_dir"]))
            report = evaluate(selection_path, plan, cls.root / ("independent-" + str(index)))
            cls.runs.append({"fixture": fixture, "case": case, "output": output,
                             "summary": summary, "manifest": manifest, "evaluation": report})

    def test_two_modules_complete_four_stages_with_unique_successful_selection(self):
        self.assertEqual(len(self.runs), 2)
        expected_paths = {"interval_ops.py", "text_rules.py"}
        observed_paths = set()
        for run in self.runs:
            with self.subTest(case=run["case"]["case_id"]):
                summary, result = run["summary"], run["evaluation"]
                observed_paths.update(unit["path"] for unit in run["manifest"]["inventory"])
                self.assertEqual(summary["stages"]["stage1"], "ready")
                self.assertEqual(summary["stages"]["stage2"], "complete")
                self.assertEqual(summary["stages"]["stage3"], "unique_survivor")
                self.assertEqual(summary["generated_test_processes"], 6)
                self.assertEqual(summary["independent_evaluation"], "separate_stage4_invocation_required")
                self.assertEqual(result["processes_executed"], 8)
                self.assertTrue(result["controls_valid"])
                self.assertTrue(result["pool_contains_successful_candidate"])
                self.assertTrue(result["selection_success"])
                self.assertTrue(result["selection_success_given_pool_success"])
                self.assertEqual(sorted(item["status"] for item in result["candidate_results"].values()), ["fail", "pass"])
                self.assertEqual(result["candidate_results"][result["selected"]]["status"], "pass")
                self.assertEqual(result["selection_sha256"], file_digest(run["output"] / "stage3" / "selection.json"))
                self.assertTrue(pipeline.verify(run["output"])["verified"])
        self.assertEqual(observed_paths, expected_paths)

    def test_private_evaluation_and_provenance_never_enter_model_requests(self):
        for run in self.runs:
            requests = sorted((run["output"] / "stage2-model-calls").glob("*/request.json"))
            self.assertEqual(len(requests), 3)
            for path in requests:
                raw = path.read_text()
                for excluded in (
                    run["fixture"]["evaluation_dir"], run["fixture"]["reference_dir"],
                    "test_independent.py", "engineering-expectations.json", "expected_independent_status",
                    "synthetic-local-origin-",
                ):
                    self.assertNotIn(excluded, raw)
                packet = json.loads(raw)
                if packet["phase"] == "review":
                    review_input = packet["input"]
                    self.assertFalse(set(review_input) & {"unit", "inventory", "outcomes", "execution", "witnesses", "candidates"})
                    serialized = json.dumps(review_input)
                    for candidate in run["manifest"]["candidates"]:
                        self.assertNotIn(candidate["candidate_id"], serialized)

    def test_stage1_lock_tamper_prevents_resume(self):
        run = self.runs[0]
        path = run["output"] / "stage1" / "stage1.lock.json"
        original = path.read_bytes()
        changed = json.loads(original)
        changed["code_sha256"]["forged_source.py"] = "0" * 64
        try:
            path.write_text(json.dumps(changed))
            with self.assertRaises(ValueError):
                pipeline.generate_stage(run["output"] / "stage1" / "manifest.json",
                                        self.root / "tampered-resume", self.protocol,
                                        self.demo["provider"], allow_command=True)
        finally:
            path.write_bytes(original)
        self.assertFalse((self.root / "tampered-resume-model-calls").exists())

    def test_stage2_artifact_tamper_prevents_selection(self):
        run = self.runs[0]
        path = run["output"] / "stage2" / "results.json"
        original = path.read_bytes()
        changed = json.loads(original)
        changed["units"][0]["outcomes"] = {
            key: "pass" for key in changed["units"][0]["outcomes"]}
        try:
            path.write_text(json.dumps(changed))
            with self.assertRaisesRegex(ValueError, "Stage2 artifacts changed"):
                pipeline.selection_stage(run["output"] / "stage2", self.root / "tampered-selection")
        finally:
            path.write_bytes(original)
        self.assertFalse((self.root / "tampered-selection").exists())

    def test_baseline_arm_never_constructs_or_calls_model_provider(self):
        protocol = copy.deepcopy(self.protocol)
        protocol["arm"] = "existing_tests_only"
        output = self.root / "baseline"
        with patch.object(pipeline, "CommandProvider", side_effect=AssertionError("Baseline invoked provider")):
            summary = pipeline.run(self.runs[0]["case"], protocol, self.demo["provider"], output)
        self.assertEqual(summary["status"], "complete")
        self.assertEqual(summary["stages"]["stage2"], "skipped_existing_tests_only")
        self.assertEqual(summary["model_accounting"]["calls"], 0)
        self.assertEqual(summary["generated_test_processes"], 0)
        self.assertIsNone(summary["selection"]["selected"])
        self.assertEqual(summary["selection"]["recommendation"], summary["selection"]["candidate_order"][0])
        self.assertFalse((output / "stage2-model-calls").exists())
        self.assertEqual(summary["independent_evaluation"], "separate_stage4_invocation_required")
        self.assertEqual(summary["selection"]["comparability"], self.runs[0]["summary"]["selection"]["comparability"])

    def test_changed_public_issue_invalidates_comparison_even_with_same_pool(self):
        protocol = copy.deepcopy(self.protocol)
        protocol["arm"] = "existing_tests_only"
        case = copy.deepcopy(self.runs[0]["case"])
        case["issue"] += "\nDifferent public issue context."
        summary = pipeline.run(case, protocol, self.demo["provider"], self.root / "changed-issue")
        original = self.runs[0]["summary"]["selection"]
        self.assertEqual(summary["selection"]["candidate_order"], original["candidate_order"])
        self.assertNotEqual(summary["selection"]["comparability"]["protocol_sha256"],
                            original["comparability"]["protocol_sha256"])

    def test_changed_external_test_driver_prevents_stage_resume(self):
        run = self.runs[0]
        driver = str(Path(run["case"]["available_tests"]["command"][1]).resolve())
        real_digest = pipeline.file_digest
        def changed_digest(path):
            return "0" * 64 if str(Path(path).resolve()) == driver else real_digest(path)
        with patch.object(pipeline, "file_digest", side_effect=changed_digest), \
                patch.object(pipeline, "code_fingerprint", return_value=read_json(run["output"] / "stage1/stage1.lock.json")["code_sha256"]):
            with self.assertRaisesRegex(ValueError, "Available-test driver changed"):
                pipeline.verify_stage1(run["output"] / "stage1/manifest.json")


if __name__ == "__main__":
    unittest.main()
