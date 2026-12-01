"""Synthetic checks only: never open reserved benchmark data or outcomes."""

import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import evaluate_native as evaluator


MODULE = "sympy/example/tests/test_example.py"


def output(entries, summary, close="OK"):
    return (f"{MODULE}[{len(entries)}] \n"
            + "\n".join(entries) + f" [{close}]\n\n"
            + f"tests finished: {summary}, in 0.01 seconds\n")


class NativeParserTests(unittest.TestCase):
    def assert_invalid(self, reason, raw, reserved):
        with self.assertRaisesRegex(evaluator.InvalidEvaluation, f"^{reason}$"):
            evaluator.parse_native(raw, reserved)

    def test_verbose_pass_and_fail_are_distinct(self):
        parsed = evaluator.parse_native(
            output(["test_one ok", "test_two F"], "1 passed, 1 failed", "FAIL"),
            [f"{MODULE}::test_one", f"{MODULE}::test_two"],
        )
        self.assertEqual(parsed["statuses"],
                         {f"{MODULE}::test_one": "pass", f"{MODULE}::test_two": "fail"})

    def test_ansi_and_wrapped_summary(self):
        raw = output(["test_one \x1b[32mok\x1b[0m", "test_two f"],
                     "1 passed,\n1 expected to fail")
        self.assertEqual(evaluator.parse_native(raw, [f"{MODULE}::test_one"])
                         ["counts"]["xfail"], 1)

    def test_reserved_skip_is_inconclusive(self):
        self.assert_invalid("reserved_skip_or_expected_status_inconclusive",
                            output(["test_one Slow w"], "0 passed, 1 skipped"),
                            [f"{MODULE}::test_one"])

    def test_nonreserved_skip_is_counted(self):
        parsed = evaluator.parse_native(
            output(["test_one ok", "test_two Timeout T"], "1 passed, 1 skipped"),
            [f"{MODULE}::test_one"])
        self.assertEqual(parsed["counts"]["skip"], 1)

    def test_summary_alone_cannot_establish_reserved_pass(self):
        self.assert_invalid("native_summary_count_mismatch",
                            "tests finished: 1 passed, in 0.01 seconds\n",
                            [f"{MODULE}::test_one"])

    def test_declared_count_must_match_observed(self):
        self.assert_invalid("native_module_count_mismatch",
                            output(["test_one ok"], "1 passed").replace("[1]", "[2]"),
                            [f"{MODULE}::test_one"])

    def test_duplicate_reserved_identity_is_rejected(self):
        self.assert_invalid("reserved_test_missing_or_duplicate",
                            output(["test_one ok", "test_one ok"], "2 passed"),
                            [f"{MODULE}::test_one"])

    def test_exception_cannot_be_scored_as_repair_failure(self):
        self.assert_invalid("native_test_exception_inconclusive",
                            output(["test_one E"], "0 passed, 1 exceptions", "FAIL"),
                            [f"{MODULE}::test_one"])

    def test_import_error_cannot_be_scored_as_success(self):
        self.assert_invalid("native_import_error",
                            output(["test_one ok"], "1 passed") + "ImportError: synthetic\n",
                            [f"{MODULE}::test_one"])


class NativeIntegrityTests(unittest.TestCase):
    def test_bare_identity_resolves_unique_top_level_definition(self):
        with tempfile.TemporaryDirectory() as directory:
            checkout = Path(directory)
            module = checkout / MODULE
            module.parent.mkdir(parents=True)
            module.write_text("def test_example():\n    assert True\n")
            groups = {"FAIL_TO_PASS": ["test_example"], "PASS_TO_PASS": []}
            self.assertEqual(evaluator.normalize_reserved(groups, checkout, [MODULE]),
                             {"FAIL_TO_PASS": [f"{MODULE}::test_example"], "PASS_TO_PASS": []})

    def test_bare_identity_ambiguity_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            checkout = Path(directory)
            modules = [MODULE, "sympy/another/tests/test_example.py"]
            for name in modules:
                module = checkout / name
                module.parent.mkdir(parents=True)
                module.write_text("def test_example():\n    pass\n")
            with self.assertRaisesRegex(evaluator.InvalidEvaluation,
                                        "reserved_bare_identity_missing_or_ambiguous"):
                evaluator.normalize_reserved({"FAIL_TO_PASS": ["test_example"]}, checkout, modules)

    def test_nested_definition_cannot_resolve_bare_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            checkout = Path(directory)
            module = checkout / MODULE
            module.parent.mkdir(parents=True)
            module.write_text("def helper():\n    def test_example():\n        pass\n")
            with self.assertRaisesRegex(evaluator.InvalidEvaluation,
                                        "reserved_bare_identity_missing_or_ambiguous"):
                evaluator.normalize_reserved({"FAIL_TO_PASS": ["test_example"]}, checkout, [MODULE])

    def test_explicit_identity_remains_supported(self):
        groups = {"FAIL_TO_PASS": [f"{MODULE}:test_example"]}
        self.assertEqual(evaluator.normalize_reserved(groups, Path("unused"), []),
                         {"FAIL_TO_PASS": [f"{MODULE}::test_example"]})

    def test_mixed_identity_duplicate_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            checkout = Path(directory)
            module = checkout / MODULE
            module.parent.mkdir(parents=True)
            module.write_text("def test_example():\n    pass\n")
            groups = {"FAIL_TO_PASS": ["test_example"],
                      "PASS_TO_PASS": [f"{MODULE}::test_example"]}
            with self.assertRaisesRegex(evaluator.InvalidEvaluation, "duplicate_normalized_reserved_tests"):
                evaluator.normalize_reserved(groups, checkout, [MODULE])

    def test_patch_module_index_ignores_removed_and_nonpython_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "synthetic.patch"
            source.write_text(f"+++ b/{MODULE}\n+++ /dev/null\n+++ b/doc/example.rst\n")
            self.assertEqual(evaluator.test_patch_modules(source), [MODULE])
            source.write_text("+++ b/sympy/../outside.py\n")
            with self.assertRaisesRegex(evaluator.InvalidEvaluation, "invalid_reserved_module_path"):
                evaluator.test_patch_modules(source)

    def test_separate_attempts_preserve_original_paths(self):
        original = evaluator.attempt_paths()
        second = evaluator.attempt_paths("attempt2")
        third = evaluator.attempt_paths("attempt3")
        self.assertEqual(original[1].name, "native-evaluation.json")
        self.assertEqual(second[1].name, "native-evaluation-attempt2.json")
        self.assertEqual(len({original[0], second[0], third[0]}), 3)
        with self.assertRaisesRegex(evaluator.InvalidEvaluation, "invalid_evaluation_attempt"):
            evaluator.attempt_paths("../overwrite")

    def test_existing_attempt_report_prevents_any_execution(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(evaluator, "EXP", root), patch.object(evaluator, "PRIVATE", root):
                _, report = evaluator.attempt_paths("attempt2")
                report.write_bytes(b"preserved evidence")
                with patch.object(evaluator, "evaluate") as execute:
                    with self.assertRaisesRegex(evaluator.InvalidEvaluation, "native_report_already_exists"):
                        evaluator.execute_authorized_run("attempt2")
                execute.assert_not_called()
                self.assertEqual(report.read_bytes(), b"preserved evidence")

    def test_reserved_identity_rejects_traversal(self):
        with self.assertRaisesRegex(evaluator.InvalidEvaluation, "invalid_reserved_module_path"):
            evaluator.test_identity("sympy/../outside.py:test_example")

    def test_locked_files_reject_traversal_noncanonical_and_symlinks(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            original = root / "original.txt"
            original.write_text("synthetic")
            (root / "linked.txt").symlink_to(original)
            with patch.object(evaluator, "ROOT", root):
                for name in ("../outside.txt", "./original.txt", "a//b"):
                    with self.subTest(name=name), self.assertRaisesRegex(
                            evaluator.InvalidEvaluation, "invalid_locked_path"):
                        evaluator.local_file(name)
                with self.assertRaisesRegex(evaluator.InvalidEvaluation, "symlink_in_locked_path"):
                    evaluator.local_file("linked.txt")

    def test_hash_lock_detects_changed_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            target = root / "input.txt"
            target.write_bytes(b"synthetic")
            expected = hashlib.sha256(target.read_bytes()).hexdigest()
            with patch.object(evaluator, "ROOT", root):
                evaluator.check_hashes({"input.txt": expected})
                target.write_bytes(b"changed")
                with self.assertRaisesRegex(evaluator.InvalidEvaluation, "locked_file_hash_mismatch"):
                    evaluator.check_hashes({"input.txt": expected})

    def test_exclusive_run_rejects_overlap_and_cleans_up(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(evaluator, "PRIVATE", Path(directory).resolve()):
                with evaluator.exclusive_run():
                    with self.assertRaisesRegex(evaluator.InvalidEvaluation,
                                                "native_evaluator_already_running"):
                        with evaluator.exclusive_run():
                            self.fail("overlapping evaluator was allowed")
                self.assertFalse((evaluator.PRIVATE / "native-work/003-harness-correction.running").exists())


if __name__ == "__main__":
    unittest.main()
