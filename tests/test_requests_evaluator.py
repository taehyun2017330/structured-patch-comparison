"""Synthetic XML/node/attempt checks without opening benchmark data."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from scripts import evaluate_midterm_requests as evaluator


class RequestsEvaluatorTests(unittest.TestCase):
    def parse(self, text, nodes):
        with tempfile.TemporaryDirectory() as directory:
            xml = Path(directory) / "synthetic.xml"
            xml.write_text(text)
            return evaluator.parse_junit(xml, nodes)

    def test_method_and_parameter_identity(self):
        element = ET.fromstring('<testcase classname="tests.test_example.TestExample" '
                                'file="tests/test_example.py" name="test_case[a-b]"/>')
        self.assertEqual(evaluator.xml_identity(element),
                         "tests/test_example.py::TestExample::test_case[a-b]")

    def test_module_function_identity(self):
        element = ET.fromstring('<testcase classname="tests.test_example" '
                                'file="tests/test_example.py" name="test_case"/>')
        self.assertEqual(evaluator.xml_identity(element), "tests/test_example.py::test_case")

    def test_path_traversal_and_option_injection_rejected(self):
        for value in ("../tests/test_example.py::test_case", "-option.py::test_case",
                      "/tests/test_example.py::test_case", "tests/test_example.py::test_case\n--option"):
            with self.subTest(value=value), self.assertRaises(evaluator.InvalidEvaluation):
                evaluator.node_identity(value)

    def test_pass_and_failure_parse_without_conflation(self):
        parsed = self.parse('''<testsuites><testsuite tests="2" failures="1" errors="0" skipped="0">
          <testcase classname="tests.test_example" file="tests/test_example.py" name="test_one"/>
          <testcase classname="tests.test_example" file="tests/test_example.py" name="test_two"><failure/></testcase>
        </testsuite></testsuites>''',
                            ["tests/test_example.py::test_one", "tests/test_example.py::test_two"])
        self.assertEqual(parsed["counts"], {"pass": 1, "fail": 1, "error": 0, "skip": 0})

    def test_skipped_reserved_test_is_inconclusive(self):
        with self.assertRaisesRegex(evaluator.InvalidEvaluation, "reserved_skip_or_expected_status_inconclusive"):
            self.parse('''<testsuite tests="1" failures="0" errors="0" skipped="1">
              <testcase classname="tests.test_example" file="tests/test_example.py" name="test_one"><skipped/></testcase>
            </testsuite>''', ["tests/test_example.py::test_one"])

    def test_runtime_error_is_inconclusive(self):
        with self.assertRaisesRegex(evaluator.InvalidEvaluation, "native_test_exception_inconclusive"):
            self.parse('''<testsuite tests="1" failures="0" errors="1" skipped="0">
              <testcase classname="tests.test_example" file="tests/test_example.py" name="test_one"><error/></testcase>
            </testsuite>''', ["tests/test_example.py::test_one"])

    def test_call_stage_network_exception_is_inconclusive(self):
        with self.assertRaisesRegex(evaluator.InvalidEvaluation, "native_environment_failure_inconclusive"):
            self.parse('''<testsuite tests="1" failures="1" errors="0" skipped="0">
              <testcase classname="tests.test_example" file="tests/test_example.py" name="test_one">
                <failure message="requests.exceptions.ConnectionError: unavailable">synthetic traceback</failure>
              </testcase>
            </testsuite>''', ["tests/test_example.py::test_one"])

    def test_duplicate_reserved_test_is_rejected(self):
        with self.assertRaisesRegex(evaluator.InvalidEvaluation, "reserved_test_missing_duplicate_or_extra"):
            self.parse('''<testsuite tests="2" failures="0" errors="0" skipped="0">
              <testcase classname="tests.test_example" file="tests/test_example.py" name="test_one"/>
              <testcase classname="tests.test_example" file="tests/test_example.py" name="test_one"/>
            </testsuite>''', ["tests/test_example.py::test_one"])

    def test_declared_count_is_checked(self):
        with self.assertRaisesRegex(evaluator.InvalidEvaluation, "native_xml_count_mismatch"):
            self.parse('''<testsuite tests="2" failures="0" errors="0" skipped="0">
              <testcase classname="tests.test_example" file="tests/test_example.py" name="test_one"/>
            </testsuite>''', ["tests/test_example.py::test_one"])

    def test_absent_reserved_test_is_rejected(self):
        with self.assertRaisesRegex(evaluator.InvalidEvaluation, "reserved_test_missing_duplicate_or_extra"):
            self.parse('''<testsuite tests="1" failures="0" errors="0" skipped="0">
              <testcase classname="tests.test_example" file="tests/test_example.py" name="test_one"/>
            </testsuite>''', ["tests/test_example.py::test_missing"])

    def test_attempt_paths_and_existing_reports_are_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(evaluator, "PRIVATE", Path(directory) / "private"), \
                 patch.object(evaluator, "EXP", Path(directory) / "public"):
                work, report = evaluator.paths(evaluator.CASES[0], "attempt1")
                self.assertNotEqual(work, evaluator.paths(evaluator.CASES[0], "attempt2")[0])
                report.parent.mkdir(parents=True)
                report.write_bytes(b"preserve")
                with patch.object(evaluator, "evaluate") as evaluate:
                    with self.assertRaisesRegex(evaluator.InvalidEvaluation, "evaluation_attempt_already_exists"):
                        evaluator.execute(evaluator.CASES[0], "attempt1")
                evaluate.assert_not_called()
                self.assertEqual(report.read_bytes(), b"preserve")

    def test_secondary_requires_infrastructure_error(self):
        assertions_only = {"status": "inconclusive", "controls": {
            "reference": {"valid": True, "success": False},
            "base": {"valid": True, "success": False}}}
        self.assertFalse(evaluator.should_run_secondary(assertions_only))
        infrastructure = {"status": "inconclusive", "controls": {
            "reference": {"valid": False, "invalid_reason": "native_timeout"}}}
        self.assertTrue(evaluator.should_run_secondary(infrastructure))
        self.assertFalse(evaluator.should_run_secondary({"status": "valid", "controls": {
            "reference": {"valid": True, "success": True}}}))

    def test_both_generation_freeze_schemas_check_source_bytes(self):
        for case_key, files_key in (("case_id", "files"), ("case", "artifacts_sha256")):
            with self.subTest(case_key=case_key), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                source = root / "source.txt"
                source.write_bytes(b"synthetic source")
                protocol = root / "protocol-freeze.json"
                protocol.write_text(json.dumps({"source_files": {"source.txt": evaluator.sha(source)}}))
                freeze = root / "generation-freeze.json"
                freeze.write_text(json.dumps({case_key: "synthetic", files_key: {
                    "protocol-freeze.json": evaluator.sha(protocol)}}))
                with patch.object(evaluator, "ROOT", root), patch.object(evaluator.common, "ROOT", root):
                    evaluator.verify_generation_freeze("synthetic", freeze, {})
                    source.write_bytes(b"changed")
                    with self.assertRaisesRegex(evaluator.InvalidEvaluation, "locked_file_hash_mismatch"):
                        evaluator.verify_generation_freeze("synthetic", freeze, {})

    def test_library_snapshot_detects_source_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            checkout = Path(directory)
            library = checkout / "requests"
            library.mkdir()
            source = library / "models.py"
            source.write_bytes(b"synthetic source")
            before = evaluator.library_snapshot(checkout)
            source.write_bytes(b"changed")
            self.assertNotEqual(before, evaluator.library_snapshot(checkout))


if __name__ == "__main__":
    unittest.main()
