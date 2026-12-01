"""Synthetic post-lock aggregation/admission tests; no reserved data opened."""

import unittest

from scripts import evaluate_testbench_quality as evaluator


class TestbenchQualityTests(unittest.TestCase):
    def test_repeats_must_agree_and_errors_remain_errors(self):
        self.assertEqual(evaluator.stable(["pass", "pass"]), "pass")
        self.assertEqual(evaluator.stable(["fail", "fail"]), "fail")
        for states in (["pass", "fail"], ["error", "error"], ["pass"]):
            self.assertEqual(evaluator.stable(states), "error")

    def test_abstained_and_invalid_functions_are_not_added(self):
        def item(name, status):
            return {"test_id": name, "validity": {"status": status, "independent_of_outcomes": True}}
        valid = item("test_valid", "valid")
        arm = {"raw_tests": [valid, item("test_abstained", "abstain"), item("test_invalid", "invalid")],
               "admitted_tests": [{"test_id": "test_valid"}]}
        self.assertEqual(evaluator.admitted_tests(arm), [valid])

    def test_inconsistent_admission_records_fail_closed(self):
        with self.assertRaisesRegex(evaluator.sympy_evaluator.InvalidEvaluation, "admission_record_mismatch"):
            evaluator.admitted_tests({"raw_tests": [], "admitted_tests": [{"test_id": "test_extra"}]})


if __name__ == "__main__":
    unittest.main()
