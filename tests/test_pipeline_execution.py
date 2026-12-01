"""Synthetic engineering checks only; no real benchmark or external model calls."""
import json
from pathlib import Path
import sys
import tempfile
import textwrap
import unittest

from repair_pipeline.execution import execute_test, validate_checks
from repair_pipeline.stage3_selection import select


class PipelineExecutionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="generic-pipeline-check-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.counter = 0

    def run_fixture(self, sources, test=None, checks=None, targets=None, timeout=5, max_output_bytes=1048576):
        self.counter += 1
        fixture = self.root / str(self.counter)
        fixture.mkdir()
        checkouts = {}
        target_map = {}
        for label, source in sources.items():
            checkout = fixture / label
            checkout.mkdir()
            (checkout / "sample.py").write_text(textwrap.dedent(source), encoding="utf-8")
            checkouts[label] = checkout
            target_map[label] = targets or [{"path": "sample.py", "qualified_name": "target", "witness_lines": []}]
        return execute_test(
            textwrap.dedent(test or '''
                from sample import target
                def run_case():
                    check_call("value", target)
            '''), target_map, checkouts, sys.executable, fixture / "output",
            checks=checks or [{"id": "value", "args": [2], "expected": 4}], timeout_seconds=timeout,
            max_output_bytes=max_output_bytes,
        )

    def test_repeated_generic_call_is_discriminator_and_preserves_raw_evidence(self):
        result = self.run_fixture({"base": "def target(x): return x * 2\n", "A": "def target(x): return x + 2\n", "B": "def target(x): return x * 3\n"})
        self.assertEqual(result["outcomes"], {"base": "pass", "A": "pass", "B": "fail"})
        self.assertEqual(result["process_count"], 6)
        self.assertTrue(result["completed"])
        for label, runs in result["runs"].items():
            self.assertTrue(result["diagnostics"][label]["stable"])
            for run in runs:
                directory = Path(run["directory"])
                self.assertTrue(all((directory / filename).exists() for filename in
                                    ("manifest.json", "raw-result.json", "stdout.log", "stderr.log", "process.json")))
                self.assertTrue(run["result"]["observations"][0]["reached_target"])

    def test_unrelated_observation_after_real_target_call_is_unknown(self):
        result = self.run_fixture({"A": "def target(x): return x * 2\n"}, '''
            from sample import target
            def unrelated(x): return 4
            def run_case():
                target(2)
                try:
                    check_call("value", unrelated)
                except Exception:
                    pass
        ''')
        self.assertEqual(result["outcomes"]["A"], "unknown")
        self.assertEqual(result["diagnostics"]["A"]["kind"], "callable_is_not_declared_target")

    def test_missing_observations_never_pass(self):
        result = self.run_fixture({"A": "def target(x): return x * 2\n"}, '''
            from sample import target
            def run_case():
                assert target(2) == 4
        ''')
        self.assertEqual(result["outcomes"]["A"], "unknown")
        self.assertEqual(result["diagnostics"]["A"]["kind"], "missing_observations")

    def test_one_missing_declared_check_makes_all_evidence_unknown(self):
        checks = [{"id": "value", "args": [2], "expected": 4}, {"id": "second", "args": [3], "expected": 6}]
        result = self.run_fixture({"A": "def target(x): return x * 2\n"}, checks=checks)
        self.assertEqual(result["outcomes"]["A"], "unknown")

    def test_caught_duplicate_check_remains_unknown(self):
        result = self.run_fixture({"A": "def target(x): return x * 2\n"}, '''
            from sample import target
            def run_case():
                check_call("value", target)
                try:
                    check_call("value", target)
                except Exception:
                    pass
        ''')
        self.assertEqual(result["outcomes"]["A"], "unknown")

    def test_network_guard_is_unknown_even_when_caught(self):
        result = self.run_fixture({"A": '''
            import socket
            def target(x):
                assert isinstance(socket.socket, type)
                sock = socket.socket()
                try:
                    try:
                        sock.connect(("127.0.0.1", 9))
                    except Exception:
                        pass
                finally:
                    sock.close()
                return 4
        '''})
        self.assertEqual(result["outcomes"]["A"], "unknown")
        self.assertEqual(result["diagnostics"]["A"]["kind"], "network_guard")
        self.assertFalse(result["completed"])

    def test_caught_subprocess_guard_is_unknown(self):
        result = self.run_fixture({"A": '''
            import subprocess
            import sys
            def target(x):
                try:
                    subprocess.run([sys.executable, "-c", "pass"])
                except Exception:
                    pass
                return 4
        '''})
        self.assertEqual(result["outcomes"]["A"], "unknown")
        self.assertEqual(result["diagnostics"]["A"]["kind"], "process_guard")

    def test_wrong_witness_path_is_unknown(self):
        result = self.run_fixture({"A": "def target(x):\n    if x == 99:\n        return 0\n    return 4\n"},
                                  targets=[{"path": "sample.py", "qualified_name": "target", "witness_lines": [3]}])
        self.assertEqual(result["outcomes"]["A"], "unknown")
        self.assertFalse(result["runs"]["A"][0]["result"]["observations"][0]["witness_satisfied"])
        self.assertFalse(result["completed"])

    def test_explicit_witness_is_checked(self):
        result = self.run_fixture({"A": "def target(x):\n    return x * 2\n"},
                                  targets=[{"path": "sample.py", "qualified_name": "target", "witness_lines": [2]}])
        self.assertEqual(result["outcomes"]["A"], "pass")

    def test_unreviewed_exception_and_fixture_failures_are_unknown(self):
        result = self.run_fixture({"A": "def target(x): raise NameError('synthetic defect')\n"})
        self.assertEqual(result["outcomes"]["A"], "unknown")
        fixture_result = self.run_fixture({"A": "def target(x): return 4\n"}, '''
            def run_case():
                raise AssertionError("fixture failure")
        ''')
        self.assertEqual(fixture_result["outcomes"]["A"], "unknown")
        self.assertEqual(fixture_result["diagnostics"]["A"]["kind"], "harness_error")

    def test_reviewed_regression_exception_is_failure(self):
        result = self.run_fixture({"A": "def target(x): raise NameError('synthetic defect')\n"},
                                  checks=[{"id": "value", "args": [2], "expected": 4, "allow_exception_failure": True}])
        self.assertEqual(result["outcomes"]["A"], "fail")

    def test_environment_exception_is_not_regression_failure(self):
        result = self.run_fixture({"A": "def target(x): raise ImportError('missing synthetic dependency')\n"},
                                  checks=[{"id": "value", "args": [2], "expected": 4, "allow_exception_failure": True}])
        self.assertEqual(result["outcomes"]["A"], "unknown")

    def test_environment_exception_is_unknown_under_mismatched_exception_contract(self):
        result = self.run_fixture({"A": "def target(x): raise ImportError('missing dependency')\n"},
                                  checks=[{"id": "value", "args": [2], "expected_exception": "ValueError"}])
        self.assertEqual(result["outcomes"]["A"], "unknown")

    def test_nested_same_name_is_not_the_declared_outer_target(self):
        result = self.run_fixture({"A": "def target(x):\n    def target(x): return 4\n    return target\n"}, '''
            from sample import target
            def run_case():
                check_call("value", target(2))
        ''')
        self.assertEqual(result["outcomes"]["A"], "unknown")

    def test_expected_exception_is_authoritative_when_declared(self):
        result = self.run_fixture({"A": "def target(x): raise ValueError('invalid input')\n", "B": "def target(x): return 4\n"},
                                  checks=[{"id": "value", "args": [2], "expected_exception": {"type": "builtins.ValueError", "message": "invalid input"}}])
        self.assertEqual(result["outcomes"], {"A": "pass", "B": "fail"})

    def test_fresh_processes_detect_external_state_instability(self):
        result = self.run_fixture({"A": '''
            from pathlib import Path
            def target(x):
                state = Path("counter")
                value = int(state.read_text()) + 1 if state.exists() else 1
                state.write_text(str(value))
                return value
        '''})
        self.assertEqual(result["outcomes"]["A"], "unknown")
        self.assertEqual(result["diagnostics"]["A"]["kind"], "unstable_repetitions")
        self.assertFalse(result["completed"])
        self.assertEqual(result["diagnostics"]["A"]["process_statuses"], ["fail", "fail"])

    def test_opaque_object_and_bool_integer_confusion_do_not_pass(self):
        opaque = self.run_fixture({"A": "def target(x): return object()\n"})
        self.assertEqual(opaque["outcomes"]["A"], "unknown")
        boolean = self.run_fixture({"A": "def target(x): return True\n"}, checks=[{"id": "value", "args": [2], "expected": 1}])
        self.assertEqual(boolean["outcomes"]["A"], "fail")

    def test_bound_method_receives_reviewed_json_args(self):
        result = self.run_fixture({"A": '''
            class Calculator:
                def __init__(self, factor): self.factor = factor
                def target(self, x): return self.factor * x
        '''}, '''
            from sample import Calculator
            def run_case():
                fixture = Calculator(2)
                check_call("value", fixture.target)
        ''', targets=[{"path": "sample.py", "qualified_name": "Calculator.target", "witness_lines": []}])
        self.assertEqual(result["outcomes"]["A"], "pass")

    def test_timeout_records_incomplete_unknown(self):
        result = self.run_fixture({"A": "def target(x):\n    while True:\n        pass\n"}, timeout=0.2)
        self.assertFalse(result["completed"])
        self.assertEqual(result["outcomes"]["A"], "unknown")
        self.assertEqual(result["process_count"], 2)
        self.assertTrue(all(run["timed_out"] for run in result["runs"]["A"]))

    def test_target_file_mutation_is_unknown(self):
        result = self.run_fixture({"A": '''
            from pathlib import Path
            def target(x):
                path = Path(__file__)
                path.write_text(path.read_text() + "\\n# modification\\n")
                return 4
        '''})
        self.assertEqual(result["outcomes"]["A"], "unknown")
        self.assertEqual(result["diagnostics"]["A"]["kind"], "target_source_changed")
        self.assertFalse(result["completed"])

    def test_noisy_import_is_unknown_and_retained_output_is_bounded(self):
        result = self.run_fixture({"A": "import os\nos.write(1, b'x' * 524288)\ndef target(x): return 4\n"},
                                  max_output_bytes=4096)
        self.assertEqual(result["outcomes"]["A"], "unknown")
        self.assertEqual(result["diagnostics"]["A"]["kind"], "output_limit")
        self.assertFalse(result["completed"])
        self.assertEqual(result["process_count"], 2)
        for run in result["runs"]["A"]:
            self.assertTrue(run["output_limited"])
            self.assertLessEqual(sum(run["output_bytes_retained"].values()), 4096)
            directory = Path(run["directory"])
            self.assertLessEqual(sum((directory / name).stat().st_size for name in
                                     ("stdout.log", "stderr.log", "raw-result.json")), 4096)

    def test_oversized_target_observation_is_unknown(self):
        result = self.run_fixture({"A": "def target(x): return 'x' * 8192\n"}, max_output_bytes=4096)
        self.assertEqual(result["outcomes"]["A"], "unknown")
        self.assertEqual(result["diagnostics"]["A"]["kind"], "output_limit")
        self.assertFalse(result["completed"])

    def test_excessive_unique_trace_lines_are_bounded_and_unknown(self):
        source = "def target(x):\n    value = 0\n" + "    value += 1\n" * 200 + "    return value\n"
        result = self.run_fixture({"A": source}, max_output_bytes=4096)
        self.assertEqual(result["outcomes"]["A"], "unknown")
        self.assertEqual(result["diagnostics"]["A"]["kind"], "output_limit")
        self.assertFalse(result["completed"])
        for run in result["runs"]["A"]:
            self.assertLessEqual(sum(len(entry["lines"]) for entry in run["result"]["trace"]), 128)

    def test_invalid_reviewed_declarations_fail_before_process_launch(self):
        for checks in ([], [{"id": "x"}], [{"id": "x", "expected": float("nan")}],
                       [{"id": "x", "expected": 1, "allow_exception_failure": "yes"}],
                       [{"id": "x", "expected": 1, "expected_exception": "ValueError"}]):
            with self.subTest(checks=checks), self.assertRaises(ValueError):
                validate_checks(checks)


class PipelineSelectionTests(unittest.TestCase):
    def result(self, outcomes, admission="admitted", completed=True, test_id="test"):
        return {"test_id": test_id, "admission": admission, "completed": completed, "outcomes": outcomes}

    def test_unique_survivor_and_stable_tie_order(self):
        unique = select(["B", "A"], [self.result({"B": "fail", "A": "pass"})])
        self.assertEqual((unique["state"], unique["selected"], unique["recommendation"]), ("unique_survivor", "A", "A"))
        tie = select(["C", "B", "A"], [self.result({"C": "fail", "B": "pass", "A": "pass"})])
        self.assertEqual((tie["state"], tie["selected"], tie["recommendation"]), ("tie", None, "B"))

    def test_unknown_never_eliminates_or_selects(self):
        result = select(["A", "B"], [self.result({"A": "unknown", "B": "fail"})])
        self.assertEqual(result["survivors"], ["A"])
        self.assertEqual((result["state"], result["selected"], result["recommendation"]), ("inconclusive", None, None))

    def test_incomplete_admitted_evidence_suppresses_selection(self):
        result = select(["A", "B"], [self.result({"A": "fail", "B": "fail"}, completed=False)])
        self.assertEqual(result["survivors"], ["A", "B"])
        self.assertEqual(result["state"], "inconclusive")

    def test_unknown_has_precedence_even_after_completed_rejections(self):
        result = select(["A", "B"], [self.result({"A": "fail", "B": "fail"}),
                                       self.result({"A": "unknown", "B": "pass"}, test_id="other")])
        self.assertEqual(result["state"], "inconclusive")
        self.assertIsNone(result["recommendation"])

    def test_no_survivors_and_no_valid_tests_keep_fixed_fallback(self):
        none = select(["B", "A"], [self.result({"A": "fail", "B": "fail"})])
        self.assertEqual((none["state"], none["recommendation"]), ("no_survivors", "B"))
        invalid = select(["B", "A"], [self.result({"A": "fail", "B": "fail"}, admission="rejected")])
        self.assertEqual((invalid["state"], invalid["recommendation"]), ("no_valid_tests", "B"))

    def test_strict_result_schema(self):
        for records in ([self.result({"A": "pass"})], [self.result({"A": "pass", "B": "error"})],
                        [self.result({"A": "pass", "B": "pass"}, completed="true")]):
            with self.subTest(records=records), self.assertRaises(ValueError):
                select(["A", "B"], records)


if __name__ == "__main__":
    unittest.main()
