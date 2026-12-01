import copy
import unittest

from scripts.selection import IncompleteSelectionError, select_candidate


def generated(test_id="t1", outcomes=None, status="valid", reason="Issue specifies the expected result"):
    return {
        "test_id": test_id,
        "validity": {
            "status": status,
            "reason": reason,
            "independent_of_outcomes": True,
        },
        "outcomes": {"a": "pass", "b": "fail"} if outcomes is None else outcomes,
    }


class SelectionTests(unittest.TestCase):
    def test_empty_suite_is_available_tests_baseline(self):
        result = select_candidate(["b", "a"])
        self.assertEqual(result["selected_candidate"], "b")
        self.assertEqual(result["survivors"], ["b", "a"])
        self.assertTrue(result["tie"])
        self.assertTrue(result["fallback"])
        self.assertEqual(result["fallback_reason"], "no_valid_tests")

    def test_only_candidate_passing_every_test_survives(self):
        tests = [
            generated(outcomes={"a": "pass", "b": "fail", "c": "pass"}),
            generated("t2", {"a": "fail", "b": "pass", "c": "pass"}),
        ]
        result = select_candidate(["a", "b", "c"], tests)
        self.assertEqual(result["survivors"], ["c"])
        self.assertEqual(result["selected_candidate"], "c")
        self.assertFalse(result["fallback"])
        self.assertFalse(result["tie"])

    def test_tie_uses_frozen_order_not_alphabetical_order(self):
        test = generated(outcomes={"a": "pass", "b": "pass"})
        result = select_candidate(["b", "a"], [test])
        self.assertEqual(result["selected_candidate"], "b")
        self.assertTrue(result["tie"])
        self.assertFalse(result["fallback"])

    def test_every_candidate_failing_keeps_test_and_flags_baseline_fallback(self):
        test = generated(outcomes={"a": "fail", "b": "fail"})
        result = select_candidate(["b", "a"], [test])
        self.assertEqual(result["selected_candidate"], "b")
        self.assertEqual(result["survivors"], [])
        self.assertEqual(result["fallback_reason"], "all_candidates_fail")
        self.assertTrue(result["fallback"])
        self.assertEqual(len(result["admitted_tests"]), 1)
        self.assertEqual(result["excluded_tests"], [])

    def test_invalid_test_cannot_reject_a_candidate(self):
        invalid = generated("bad", {"a": "fail", "b": "pass"}, "invalid", "Incorrect API")
        result = select_candidate(["b", "a"], [generated(), invalid])
        self.assertEqual(result["selected_candidate"], "a")
        self.assertEqual(result["excluded_tests"], [
            {"test_id": "bad", "status": "invalid", "reason": "Incorrect API"}
        ])

    def test_unexecuted_abstention_and_invalid_error_do_not_enter_selection(self):
        tests = [
            generated("unclear", {}, "abstain", "Specification is ambiguous"),
            generated("broken", {"a": "error"}, "invalid", "Test does not collect"),
        ]
        result = select_candidate(["b", "a"], tests)
        self.assertEqual(result["fallback_reason"], "no_valid_tests")
        self.assertEqual(result["admitted_tests"], [])
        self.assertEqual(result["raw_tests"], tests)

    def test_infrastructure_error_prevents_selection_even_if_other_candidate_fails(self):
        test = generated(outcomes={"a": "error", "b": "fail"})
        with self.assertRaises(IncompleteSelectionError) as raised:
            select_candidate(["a", "b"], [test])
        audit = raised.exception.audit
        self.assertNotIn("selected_candidate", audit)
        self.assertEqual(audit["raw_tests"], [test])
        self.assertEqual(audit["infrastructure_errors"], [{"test_id": "t1", "candidate_id": "a"}])

    def test_a_later_failure_does_not_erase_an_infrastructure_error(self):
        tests = [generated(outcomes={"a": "error", "b": "pass"}), generated("t2")]
        with self.assertRaises(IncompleteSelectionError):
            select_candidate(["a", "b"], tests)

    def test_audit_preserves_metadata_and_is_detached_from_caller(self):
        tests = [generated()]
        tests[0]["probe_metadata"] = {"inputs": [1, 2]}
        original = copy.deepcopy(tests)
        result = select_candidate(["a", "b"], tests)
        self.assertEqual(tests, original)
        self.assertEqual(result["raw_tests"], original)
        self.assertEqual(result["admitted_tests"][0]["reason"], tests[0]["validity"]["reason"])
        tests[0]["probe_metadata"]["inputs"].append(3)
        self.assertEqual(result["raw_tests"], original)

    def test_candidate_ids_must_be_present_unique_and_ordered(self):
        for order in ([], ["a", "a"], [""], [None], "ab", {"a", "b"}):
            with self.subTest(order=order), self.assertRaises(ValueError):
                select_candidate(order)

    def test_duplicate_or_missing_test_ids_are_rejected(self):
        missing = generated()
        del missing["test_id"]
        for tests in ([generated(), generated()], [missing]):
            with self.subTest(tests=tests), self.assertRaises(ValueError):
                select_candidate(["a", "b"], tests)

    def test_outcomes_must_cover_candidates_and_have_unambiguous_statuses(self):
        outcomes_to_reject = [
            {"a": "pass"},
            {"a": "pass", "b": "pass", "c": "pass"},
            {"a": "pass", "b": "timeout"},
            {"a": "pass", "b": None},
            {"a": "pass", "b": True},
        ]
        for outcomes in outcomes_to_reject:
            with self.subTest(outcomes=outcomes), self.assertRaises(ValueError):
                select_candidate(["a", "b"], [generated(outcomes=outcomes)])

    def test_validity_requires_reason_and_independence_attestation(self):
        for key, value in (
            ("status", "probably_valid"), ("reason", ""),
            ("independent_of_outcomes", False), ("independent_of_outcomes", 1),
        ):
            test = generated()
            test["validity"][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                select_candidate(["a", "b"], [test])

    def test_excluded_tests_cannot_hide_unknown_candidates_or_statuses(self):
        for outcomes in ({"c": "pass"}, {"a": "maybe"}):
            with self.subTest(outcomes=outcomes), self.assertRaises(ValueError):
                select_candidate(["a", "b"], [generated(outcomes=outcomes, status="invalid")])


if __name__ == "__main__":
    unittest.main()
