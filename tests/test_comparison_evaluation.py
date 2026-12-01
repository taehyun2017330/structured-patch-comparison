"""Synthetic evaluator engineering checks; no development candidates are executed."""
import copy
import json
from pathlib import Path
import tempfile
import unittest

from repair_comparison.evaluation import (EvaluationError, aggregate_components, author_access_gate,
    classify_receipt, collapse_repeats, digest, evaluate, seal_evaluation_manifest, validate_closure, validate_controls)


def receipt(statuses):
    checks = [{"check_id": str(i), "status": status, "assertion_evaluated": status != "unknown",
               "observation_recorded": status != "unknown"} for i, status in enumerate(statuses)]
    return {"reason": "completed", "exit_code": 2 if "unknown" in statuses else 1 if "fail" in statuses else 0,
            "receipt": {"checks": checks}}


class ReceiptTests(unittest.TestCase):
    def test_partial_failure_is_retained_but_incomplete(self):
        row = classify_receipt(receipt(["fail", "unknown"]))
        self.assertEqual(row["status"], "failure")
        self.assertFalse(row["complete"])
        self.assertEqual(row["valid_counterexamples"], ["0"])

    def test_unknown_is_never_failure(self):
        self.assertEqual(classify_receipt(receipt(["unknown"]))["status"], "incomplete")

    def test_malformed_check_shapes_are_incomplete(self):
        for checks in ([None], [{"check_id": {"x": 1}}], ["not a check"]):
            self.assertEqual(classify_receipt({"reason": "completed", "exit_code": 0, "receipt": {"checks": checks}})["status"], "incomplete")

    def test_exit_mismatch_invalidates_receipt(self):
        row = receipt(["fail"])
        row["exit_code"] = 0
        self.assertEqual(classify_receipt(row)["status"], "incomplete")

    def test_unevaluated_assertion_cannot_fail(self):
        row = receipt(["fail"])
        row["receipt"]["checks"][0]["assertion_evaluated"] = False
        self.assertEqual(classify_receipt(row)["status"], "incomplete")

    def test_unstable_failure_is_unknown(self):
        result = collapse_repeats([receipt(["fail"]), receipt(["pass"])])
        self.assertEqual(result["status"], "incomplete")

    def test_missing_components_prevent_success_but_keep_failure(self):
        result = aggregate_components([{"scenario_id": "x", "component": "E1", "outcome": classify_receipt(receipt(["fail"]))}])
        self.assertEqual(result["status"], "failure")
        self.assertFalse(result["complete"])
        self.assertEqual(result["components"]["E2"]["status"], "incomplete")

    def test_repeats_must_have_same_check_collection(self):
        self.assertEqual(collapse_repeats([receipt(["pass"]), receipt(["pass", "pass"])])["status"], "incomplete")


class FrozenEvaluationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        public = self.root / "issue.txt"
        public.write_text("Public source contract")
        fixture = self.root / "adapter.py"
        fixture.write_text("# synthetic adapter")
        self.definition = {"schema_version": 1, "author": {"producer_type": "session_agent", "independence": "synthetic"},
            "allowed_sources": [{"path": str(public), "sha256": digest(public)}],
            "fixture_files": [{"path": str(fixture), "sha256": digest(fixture)}],
            "cases": [{"issue_id": "synthetic", "required_components": ["E1", "E2", "E3"], "scenarios": [
                {"scenario_id": component, "component": component, "kind": "issue_reproduction", "expected_original": "fail",
                 "property": "public behavior", "evidence": ["issue.txt"], "repeats": 2, "scenario_dir": str(self.root),
                 "command": ["{python}", "{scenario_dir}/adapter.py", "{checkout}"]} for component in ("E1", "E2", "E3")]}]}
        self.manifest_path = self.root / "sealed.json"
        seal_evaluation_manifest(self.definition, self.manifest_path)
        self.manifest = json.loads(self.manifest_path.read_text())
        self.selection = self.root / "selection.json"
        self.selection.write_text('{"selected":"a"}')
        self.targets = {}
        for target in ("original", "reference", "a", "b"):
            tree = self.root / target
            tree.mkdir()
            (tree / "code.py").write_text("# original synthetic code")
            self.targets[target] = {"path": str(tree), "sha256": digest(tree), "python": "/not/executed/python"}
        self.closure = {"evaluation_manifest_sha256": digest(self.manifest_path), "planned_run_ids": ["r"], "runs": [
            {"run_id": "r", "status": "selected", "generation_started_at": "2099-01-01T00:00:00+00:00",
             "generation_completed_at": "2099-01-01T00:00:01+00:00", "selection_frozen_at": "2099-01-01T00:00:02+00:00",
             "selection_path": str(self.selection), "selection_sha256": digest(self.selection)}],
             "max_processes": 24, "case_targets": {"synthetic": {"original": self.targets["original"], "reference": self.targets["reference"],
             "candidate_ids": ["a", "b"], "candidates": {k: self.targets[k] for k in ("a", "b")}}}}
        self.closure_path = self.root / "closure.json"

    def tearDown(self):
        self.temp.cleanup()

    def run_evaluation(self, runner=None):
        self.closure_path.write_text(json.dumps(self.closure))
        def default(scenario, target, location, python, directory):
            return receipt(["fail" if target in ("original", "b") else "pass"])
        evaluate(self.manifest_path, self.closure_path, self.root / "out", executor=runner or default)
        return [json.loads(line) for line in (self.root / "out/independent_evaluation.jsonl").read_text().splitlines()]

    def test_all_candidates_run_even_unselected_failure(self):
        rows = self.run_evaluation()
        self.assertEqual({r["candidate_id"] for r in rows}, {"a", "b"})
        self.assertEqual([r["status"] for r in rows], ["success", "failure"])
        self.assertTrue(all(r["complete"] for r in rows))

    def test_invalid_reference_preserves_raw_outcome_not_scored_failure(self):
        def runner(scenario, target, *_):
            return receipt(["fail"])
        rows = self.run_evaluation(runner)
        self.assertEqual(rows[1]["status"], "incomplete")
        self.assertEqual(rows[1]["scenarios"][0]["raw_outcome"]["status"], "failure")

    def test_missing_reference_is_incomplete(self):
        del self.closure["case_targets"]["synthetic"]["reference"]
        self.assertEqual(self.run_evaluation()[0]["status"], "incomplete")

    def test_budget_exhaustion_retains_completed_component_failure(self):
        self.closure["max_processes"] = 8
        rows = self.run_evaluation()
        self.assertEqual(rows[1]["status"], "failure")
        self.assertFalse(rows[1]["complete"])
        self.assertEqual(rows[1]["components"]["E1"]["status"], "failure")

    def test_missing_run_closure_rejected(self):
        self.closure["planned_run_ids"].append("missing")
        with self.assertRaisesRegex(EvaluationError, "closure"):
            self.run_evaluation()

    def test_generation_before_freeze_rejected(self):
        self.closure["runs"][0]["generation_started_at"] = "2000-01-01T00:00:00+00:00"
        with self.assertRaisesRegex(EvaluationError, "freeze_order"):
            self.run_evaluation()

    def test_changed_selection_rejected(self):
        self.selection.write_text("changed")
        with self.assertRaisesRegex(EvaluationError, "selection_lock"):
            self.run_evaluation()

    def test_changed_fixture_rejected(self):
        (self.root / "adapter.py").write_text("changed")
        with self.assertRaisesRegex(EvaluationError, "frozen_file_changed"):
            self.run_evaluation()

    def test_changed_source_rejected(self):
        (self.root / "a/code.py").write_text("changed")
        with self.assertRaisesRegex(EvaluationError, "source_hash"):
            self.run_evaluation()

    def test_no_candidate_omitted(self):
        self.closure["case_targets"]["synthetic"]["candidate_ids"].append("c")
        with self.assertRaisesRegex(EvaluationError, "coverage"):
            self.run_evaluation()

    def test_blocked_run_closure_supported(self):
        self.closure["runs"][0].update(status="blocked", blocker="requested model unavailable")
        validate_closure(self.manifest, self.closure)

    def test_author_access_exact_allowlist(self):
        with self.assertRaisesRegex(EvaluationError, "allowlisted"):
            author_access_gate([self.selection], self.definition["allowed_sources"])

    def test_author_access_denied_even_if_allowlisted(self):
        path = self.root / "evaluator_only" / "gold.txt"
        path.parent.mkdir()
        path.write_text("not a public source")
        with self.assertRaisesRegex(EvaluationError, "forbidden"):
            author_access_gate([path], [{"path": str(path), "sha256": digest(path)}])

    def test_pre_generation_controls_reject_candidate_target(self):
        plan = {"evaluation_manifest_sha256": digest(self.manifest_path), "max_processes": 12,
                "case_targets": {"synthetic": {"original": self.targets["original"], "reference": self.targets["reference"], "a": self.targets["a"]}}}
        path = self.root / "controls.json"
        path.write_text(json.dumps(plan))
        with self.assertRaisesRegex(EvaluationError, "controls_only"):
            validate_controls(self.manifest_path, path, self.root / "controls-out")

    def test_pre_generation_controls_keep_partial_original_counterexample(self):
        plan = {"evaluation_manifest_sha256": digest(self.manifest_path), "max_processes": 12,
                "case_targets": {"synthetic": {"original": self.targets["original"], "reference": self.targets["reference"]}}}
        path = self.root / "controls.json"
        path.write_text(json.dumps(plan))
        def runner(scenario, target, *_):
            return receipt(["fail", "unknown"] if target == "original" else ["pass", "pass"])
        result = validate_controls(self.manifest_path, path, self.root / "controls-out", executor=runner)
        self.assertTrue(result["controls_valid"])
        self.assertEqual(result["candidate_execution"], "none")

    def test_cannot_fabricate_model_authorship(self):
        self.definition["author"] = {"producer_type": "model"}
        with self.assertRaisesRegex(EvaluationError, "recorded_request"):
            seal_evaluation_manifest(self.definition, self.root / "fake.json")


if __name__ == "__main__":
    unittest.main()
