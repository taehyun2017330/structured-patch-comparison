"""Portable synthetic evaluation checks; no historical or reserved data read."""

import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from repair_pipeline.common import tree_digest
from repair_pipeline.stage4_evaluation import EvaluationError, aggregate, evaluate
from repair_pipeline.stage4_evaluation.comparison import ARMS, COMPARABILITY_FIELDS
from repair_pipeline.stage4_evaluation.evaluator import _collapse


ADAPTER = '''import json
from pathlib import Path
import sys
import time
behavior = json.loads((Path(sys.argv[1]) / "behavior.json").read_text())
if behavior.get("timeout"):
    time.sleep(10)
if behavior.get("crash"):
    raise ImportError("synthetic import error")
if behavior.get("mutate"):
    (Path(sys.argv[1]) / "changed.txt").write_text("mutation")
if behavior.get("noise"):
    print("x" * behavior["noise"])
print("synthetic adapter log")
print(json.dumps(behavior["receipt"]))
sys.exit(behavior["exit_code"])
'''


def receipt(status="pass", count=2):
    return {"evaluation_status": status, "tests_executed": count,
            "failures": int(status == "fail"), "errors": int(status == "error"), "skipped": 0}


class EvaluationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.fixture = self.root / "private_fixture"
        self.fixture.mkdir()
        (self.fixture / "adapter.py").write_text(ADAPTER)
        self.checkouts = {}
        for name, status in (("base", "fail"), ("reference", "pass"), ("one", "fail"), ("two", "pass")):
            directory = self.root / name
            directory.mkdir()
            self.checkouts[name] = str(directory)
            self.behavior(name, status)
        self.selection = {
            "case_id": "synthetic_case", "arm": "structured", "candidate_order": ["one", "two"],
            "selected": "two", "recommendation": "two", "state": "selected", "survivors": ["two"],
            "candidate_hashes": {"one": "1" * 64, "two": "2" * 64},
            "comparability": {key: "a" * 64 for key in COMPARABILITY_FIELDS},
        }
        self.selection_path = self.root / "selection.json"
        self.plan = {
            "command": ["{python}", "{evaluation_dir}/adapter.py", "{checkout}"],
            "python": sys.executable, "evaluation_dir": str(self.fixture),
            "checkouts": self.checkouts, "timeout_seconds": 3, "repeats": 2,
            "pass_exit_codes": [0], "failure_exit_codes": [1],
            "require_reference_control": True, "expected_base": "fail",
        }
        self.lock()

    def behavior(self, name, status="pass", **extra):
        value = {"receipt": receipt(status), "exit_code": {"pass": 0, "fail": 1, "error": 2}[status]}
        value.update(extra)
        (Path(self.checkouts[name]) / "behavior.json").write_text(json.dumps(value))

    def lock(self):
        self.selection["checkout_sha256"] = {
            name: tree_digest(Path(path)) for name, path in self.checkouts.items() if name != "reference"}
        self.selection_path.write_text(json.dumps(self.selection))
        self.plan["selection_sha256"] = hashlib.sha256(self.selection_path.read_bytes()).hexdigest()
        self.plan["reference_sha256"] = tree_digest(Path(self.checkouts["reference"]))

    def run_evaluation(self, output="evaluation"):
        return evaluate(self.selection_path, self.plan, self.root / output)

    def test_runs_controls_and_every_candidate_and_freezes_raw_evidence(self):
        result = self.run_evaluation()
        self.assertTrue(result["controls_valid"])
        self.assertTrue(result["selection_success"])
        self.assertTrue(result["pool_contains_successful_candidate"])
        self.assertEqual(result["candidate_results"]["one"]["status"], "fail")
        self.assertEqual(result["processes_executed"], 8)
        self.assertEqual(len(list((self.root / "evaluation" / "runs").glob("*/process.json"))), 8)
        self.assertEqual((self.root / "evaluation" / "selection.json").read_bytes(), self.selection_path.read_bytes())
        self.assertEqual(tree_digest(self.fixture), result["evaluation_sha256"])

    def test_fallback_is_separate_from_actual_selection(self):
        self.selection.update(selected=None, recommendation="two", state="ambiguous", survivors=["one", "two"])
        self.lock()
        result = self.run_evaluation()
        self.assertIsNone(result["selection_success"])
        self.assertIsNone(result["selection_success_given_pool_success"])
        self.assertTrue(result["recommendation_success"])

    def test_invalid_reference_cannot_turn_any_selection_into_failure(self):
        self.behavior("reference", "fail")
        self.selection["selected"] = "one"
        self.lock()
        result = self.run_evaluation()
        self.assertFalse(result["controls_valid"])
        self.assertIsNone(result["selection_success"])
        self.assertIsNone(result["pool_contains_successful_candidate"])

    def test_invalid_base_cannot_establish_success(self):
        self.behavior("base", "pass")
        self.lock()
        result = self.run_evaluation()
        self.assertFalse(result["controls_valid"])
        self.assertIsNone(result["selection_success"])

    def test_candidate_import_error_is_unknown_even_with_failure_exit_code(self):
        self.behavior("two", crash=True)
        self.lock()
        result = self.run_evaluation()
        self.assertTrue(result["controls_valid"])
        self.assertEqual(result["candidate_results"]["two"]["status"], "unknown")
        self.assertEqual(result["candidate_results"]["two"]["runs"][0]["exit_code"], 1)
        self.assertIsNone(result["selection_success"])
        self.assertIsNone(result["pool_contains_successful_candidate"])

    def test_empty_collection_and_error_receipts_are_unknown(self):
        for name, value in (("one", receipt("pass", 0)), ("two", receipt("error"))):
            self.behavior(name, receipt=value, exit_code=0)
        self.lock()
        result = self.run_evaluation()
        self.assertTrue(result["controls_valid"])
        self.assertEqual([entry["status"] for entry in result["candidate_results"].values()], ["unknown", "unknown"])
        self.assertIsNone(result["selection_success"])

    def test_skips_and_exit_status_mismatch_are_unknown(self):
        skipped = receipt()
        skipped["skipped"] = 1
        self.behavior("one", receipt=skipped)
        self.behavior("two", receipt=receipt("fail"), exit_code=0)
        self.lock()
        result = self.run_evaluation()
        self.assertEqual([entry["status"] for entry in result["candidate_results"].values()], ["unknown", "unknown"])

    def test_timeout_is_unknown_and_bounded(self):
        self.behavior("two", timeout=True)
        self.lock()
        self.plan.update(timeout_seconds=0.2, repeats=1)
        result = self.run_evaluation()
        self.assertEqual(result["candidate_results"]["two"]["runs"][0]["reason"], "timeout")
        self.assertIsNone(result["selection_success"])

    def test_expected_collection_count_is_checked(self):
        self.plan["expected_tests"] = 3
        result = self.run_evaluation()
        self.assertFalse(result["controls_valid"])
        self.assertIsNone(result["selection_success"])

    def test_candidate_cannot_pass_a_smaller_collected_suite(self):
        self.behavior("two", receipt=receipt("pass", 1))
        self.lock()
        result = self.run_evaluation()
        self.assertTrue(result["controls_valid"])
        self.assertEqual(result["candidate_results"]["two"]["reason"], "collection_count_differs_from_controls")
        self.assertIsNone(result["selection_success"])

    def test_mutating_checkout_invalidates_evaluation(self):
        self.behavior("two", mutate=True)
        self.lock()
        result = self.run_evaluation()
        self.assertFalse(result["controls_valid"])
        self.assertIn("checkout_changed:two", result["integrity_errors"])
        self.assertIsNone(result["selection_success"])

    def test_no_successful_candidate_pool_is_false_only_with_complete_failures(self):
        self.behavior("two", "fail")
        self.lock()
        result = self.run_evaluation()
        self.assertFalse(result["pool_contains_successful_candidate"])
        self.assertFalse(result["selection_success"])
        self.assertIsNone(result["selection_success_given_pool_success"])

    def test_frozen_selection_tamper_rejected_before_process(self):
        self.selection_path.write_text(self.selection_path.read_text() + " ")
        with patch("subprocess.Popen") as launch, self.assertRaisesRegex(EvaluationError, "selection_sha256_mismatch"):
            self.run_evaluation()
        launch.assert_not_called()

    def test_checkout_tamper_rejected_before_process(self):
        self.behavior("two", "fail")
        with patch("subprocess.Popen") as launch, self.assertRaisesRegex(EvaluationError, "checkout_sha256_mismatch"):
            self.run_evaluation()
        launch.assert_not_called()

    def test_missing_controls_and_missing_checkout_binding_are_rejected(self):
        del self.plan["checkouts"]["base"]
        with self.assertRaisesRegex(EvaluationError, "missing_candidate_or_control_checkout"):
            self.run_evaluation()
        self.plan["checkouts"]["base"] = str(self.root / "base")
        del self.selection["checkout_sha256"]
        self.selection_path.write_text(json.dumps(self.selection))
        self.plan["selection_sha256"] = hashlib.sha256(self.selection_path.read_bytes()).hexdigest()
        with self.assertRaisesRegex(EvaluationError, "missing_locked_checkout_hash"):
            self.run_evaluation()

    def test_existing_evidence_is_never_overwritten(self):
        output = self.root / "evaluation"
        output.mkdir()
        (output / "preserved.txt").write_text("frozen")
        with patch("subprocess.Popen") as launch, self.assertRaisesRegex(EvaluationError, "already_exists"):
            self.run_evaluation()
        launch.assert_not_called()
        self.assertEqual((output / "preserved.txt").read_text(), "frozen")

    def test_invalid_receipt_and_malformed_plan_fail_closed(self):
        self.behavior("two", receipt="not a receipt")
        self.lock()
        self.assertIsNone(self.run_evaluation()["selection_success"])
        self.plan["command"] = "python unsafe-shell-command"
        with self.assertRaisesRegex(EvaluationError, "command_must_be_nonempty_argv"):
            self.run_evaluation("second")

    def test_process_ceiling_is_enforced_before_execution(self):
        self.plan["max_processes"] = 7
        with patch("subprocess.Popen") as launch, self.assertRaisesRegex(EvaluationError, "process_budget_exceeded"):
            self.run_evaluation()
        launch.assert_not_called()

    def test_literal_evaluation_paths_cannot_bypass_frozen_snapshot(self):
        for argument in (str(self.fixture), str(self.fixture / "adapter.py"),
                         "--start=" + str(self.fixture)):
            with self.subTest(argument=argument):
                self.plan["command"] = ["{python}", argument, "{checkout}"]
                with patch("subprocess.Popen") as launch, self.assertRaisesRegex(
                        EvaluationError, "literal_evaluation_path_requires_evaluation_dir_placeholder"):
                    self.run_evaluation()
                launch.assert_not_called()

    def test_literal_checkouts_cannot_bind_every_run_to_one_source(self):
        for key in ("base", "reference", "one", "two"):
            for argument in (self.checkouts[key], str(Path(self.checkouts[key]) / "behavior.json"),
                             "--source=" + self.checkouts[key]):
                with self.subTest(target=key, argument=argument):
                    self.plan["command"] = ["{python}", "{evaluation_dir}/adapter.py", argument]
                    with patch("subprocess.Popen") as launch, self.assertRaisesRegex(
                            EvaluationError, "literal_checkout_path_requires_checkout_placeholder"):
                        self.run_evaluation()
                    launch.assert_not_called()

    def test_external_absolute_adapter_path_remains_supported(self):
        adapter = self.root / "external_adapter.py"
        adapter.write_text(ADAPTER)
        self.plan["command"] = ["{python}", str(adapter), "{checkout}"]
        result = self.run_evaluation()
        self.assertTrue(result["selection_success"])
        self.assertIn(str(adapter.resolve()), result["evaluation_protocol"]["driver_files_sha256"])

    def test_output_ceiling_is_unknown_and_retained_logs_are_bounded(self):
        self.behavior("two", noise=20000)
        self.lock()
        self.plan.update(max_output_bytes=1024, repeats=1)
        result = self.run_evaluation()
        run = result["candidate_results"]["two"]["runs"][0]
        self.assertEqual(run["reason"], "output_limit")
        self.assertTrue(run["output_truncated"])
        self.assertEqual((self.root / "evaluation" / run["stdout"]).stat().st_size, 1024)
        self.assertIsNone(result["selection_success"])

    def test_inconsistent_repeats_are_unknown(self):
        self.assertEqual(_collapse([{"status": "pass"}, {"status": "fail"}])["status"], "unknown")


def evaluated_record(case, arm, selected="two", selected_status="pass"):
    candidate_results = {"one": {"status": "fail"}, "two": {"status": selected_status}}
    return {"case_id": case, "arm": arm, "evaluation": {
        "case_id": case, "arm": arm, "candidate_order": ["one", "two"],
        "candidate_hashes": {"one": "1" * 64, "two": "2" * 64},
        "checkout_sha256": {key: str(index) * 64 for index, key in enumerate(("base", "reference", "one", "two"))},
        "comparability": {key: "a" * 64 for key in COMPARABILITY_FIELDS},
        "evaluation_protocol_sha256": "b" * 64, "evaluation_sha256": "c" * 64,
        "evaluation_protocol": {"require_reference_control": True, "expected_base": "fail"},
        "controls_valid": True, "controls": {"base": {"status": "fail"}, "reference": {"status": "pass"}},
        "candidate_results": candidate_results, "selected": selected, "recommendation": "two",
        "pool_contains_successful_candidate": True if selected_status == "pass" else None,
        "selection_success": None if selected is None or selected_status == "unknown" else selected == "two",
        "recommendation_success": True if selected_status == "pass" else None,
    }}


class ComparisonTests(unittest.TestCase):
    def rows(self, case="complete"):
        return [evaluated_record(case, arm) for arm in ARMS]

    def test_missing_arm_does_not_change_complete_case_denominators(self):
        rows = self.rows() + self.rows("incomplete")[:-1]
        result = aggregate(rows)
        self.assertEqual(result["cases_observed"], 2)
        self.assertEqual(result["comparable_cases"], 1)
        self.assertEqual(result["excluded_cases"][0]["reasons"], ["missing_arm:structured"])
        self.assertEqual(result["arms"]["structured"]["selection_success"]["denominator"], 1)

    def test_expected_manifest_exposes_wholly_missing_cases(self):
        result = aggregate(self.rows(), expected_cases=["complete", "absent"])
        self.assertEqual(result["cases_observed"], 1)
        self.assertEqual(result["cases_expected"], 2)
        self.assertEqual(result["excluded_cases"][0]["case_id"], "absent")
        self.assertEqual(len(result["excluded_cases"][0]["reasons"]), 4)

    def test_case_outside_frozen_manifest_is_excluded(self):
        result = aggregate(self.rows(), expected_cases=["only_prespecified_case"])
        self.assertEqual(result["comparable_cases"], 0)
        self.assertIn({"case_id": "complete", "reasons": ["case_outside_expected_manifest"]}, result["excluded_cases"])

    def test_abstentions_and_recommendations_are_separate(self):
        rows = self.rows()
        rows[-1] = evaluated_record("complete", "structured", selected=None)
        result = aggregate(rows)
        metric = result["arms"]["structured"]
        self.assertEqual(metric["selection_success"]["denominator"], 0)
        self.assertEqual(metric["selection_success"]["unknown"], 1)
        self.assertEqual(metric["recommendation_success"]["rate"], 1)
        self.assertEqual(metric["pool_successful_abstentions"], 1)
        self.assertEqual(result["paired"][-1]["unknown_or_abstaining_pairs"], 1)
        self.assertEqual(result["paired_recommendations"][-1]["denominator"], 1)
        self.assertEqual(result["paired_recommendations"][-1]["both_succeed"], 1)

    def test_unknown_outcomes_are_never_added_to_failure_denominators(self):
        rows = [evaluated_record("unknown", arm, selected_status="unknown") for arm in ARMS]
        metric = aggregate(rows)["arms"]["structured"]
        self.assertEqual(metric["selection_success"], {"numerator": 0, "denominator": 0, "rate": None, "unknown": 1})
        self.assertEqual(metric["pool_contains_successful_candidate"]["unknown"], 1)

    def test_different_pool_order_budget_or_protocol_excludes_case(self):
        changes = [
            ("candidate_order", ["two", "one"]),
            ("candidate_hashes", {"one": "x" * 64, "two": "2" * 64}),
            ("comparability", {key: "d" * 64 for key in COMPARABILITY_FIELDS}),
            ("evaluation_protocol_sha256", "e" * 64),
        ]
        for key, value in changes:
            with self.subTest(key=key):
                rows = self.rows()
                rows[-1]["evaluation"][key] = value
                result = aggregate(rows)
                self.assertEqual(result["comparable_cases"], 0)
                self.assertTrue(result["excluded_cases"][0]["reasons"])

    def test_missing_controls_and_frozen_comparability_are_explicit(self):
        rows = self.rows()
        del rows[-1]["evaluation"]["controls"]["reference"]
        del rows[-1]["evaluation"]["comparability"]
        result = aggregate(rows)
        self.assertIn("missing_reference_control:structured", result["excluded_cases"][0]["reasons"])
        self.assertIn("missing_frozen_comparability:structured", result["excluded_cases"][0]["reasons"])

    def test_claimed_success_must_match_actual_selection(self):
        rows = self.rows()
        rows[-1]["evaluation"]["selected"] = "one"
        result = aggregate(rows)
        self.assertIn("inconsistent_selection_success:structured", result["excluded_cases"][0]["reasons"])

    def test_duplicate_records_are_not_silently_overwritten(self):
        rows = self.rows()
        rows.append(copy.deepcopy(rows[-1]))
        self.assertEqual(aggregate(rows)["excluded_cases"][0]["reasons"], ["duplicate_arm:structured"])

    def test_stage2_import_does_not_import_evaluator(self):
        code = "import sys; import repair_pipeline.stage2_differences; assert not any(k.startswith('repair_pipeline.stage4_evaluation') for k in sys.modules)"
        completed = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=5)
        self.assertEqual(completed.returncode, 0, completed.stderr)


if __name__ == "__main__":
    unittest.main()
