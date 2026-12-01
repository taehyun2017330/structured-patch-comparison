"""Materialize two synthetic pipeline fixtures; this does not run the pipeline.

The fixture adapter is deterministic software, not an LLM. These inputs exercise
engineering behavior only and must never become model-effectiveness evidence.
"""
import argparse
import difflib
import hashlib
import json
from pathlib import Path
import shutil
import sys
import textwrap


ROOT = Path(__file__).resolve().parents[2]


def _write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value, encoding="utf-8")


def _json(path, value):
    _write(path, json.dumps(value, indent=2, sort_keys=True) + "\n")


def _source(value):
    return textwrap.dedent(value).lstrip("\n")


def _case_specs():
    return [
        {
            "case_id": "synthetic-interval-clamp", "module": "interval_ops", "callable": "clamp",
            "contract": "clamp(value, lower, upper) must return lower when value is below lower, upper when value is above upper, and value otherwise. Numeric inputs with lower <= upper are valid and must not raise.",
            "example": {"module": "interval_ops", "callable": "clamp", "args": [-3, 0, 10], "expected": 0},
            "base": _source('''
                def clamp(value, lower, upper):
                    """Restrict a numeric value to the inclusive bounds."""
                    return value
            '''),
            "repairs": [
                _source('''
                    def clamp(value, lower, upper):
                        """Restrict a numeric value to the inclusive bounds."""
                        return max(lower, min(value, upper))
                '''),
                _source('''
                    def clamp(value, lower, upper):
                        """Restrict a numeric value to the inclusive bounds."""
                        return min(value, upper)
                '''),
            ],
            "available": _source('''
                import unittest
                from interval_ops import clamp

                class AvailableTests(unittest.TestCase):
                    def test_interior_value(self):
                        self.assertEqual(clamp(4, 0, 10), 4)
            '''),
            "independent": _source('''
                import sys
                import unittest
                from pathlib import Path
                sys.path.insert(0, str(Path.cwd()))
                from interval_ops import clamp

                class IndependentContractTests(unittest.TestCase):
                    def test_lower_boundary(self):
                        self.assertEqual(clamp(-8, -2, 9), -2)
                    def test_upper_boundary(self):
                        self.assertEqual(clamp(20, -2, 9), 9)
                    def test_interior_and_equal_bounds(self):
                        self.assertEqual(clamp(5, -2, 9), 5)
                        self.assertEqual(clamp(20, 7, 7), 7)
            '''),
        },
        {
            "case_id": "synthetic-exact-prefix", "module": "text_rules", "callable": "PrefixCleaner.remove",
            "contract": "PrefixCleaner.remove(text, prefix) must remove exactly one complete leading prefix when present and otherwise preserve text. Strings and nonempty string prefixes are valid inputs and must not raise. Repeated prefixes and partial character matches must preserve the remaining text exactly.",
            "example": {"module": "text_rules", "callable": "PrefixCleaner.remove", "args": ["xyyxname", "xy"], "expected": "yxname"},
            "base": _source('''
                class PrefixCleaner:
                    def remove(self, text, prefix):
                        """Remove at most one exact leading prefix."""
                        return text
            '''),
            "repairs": [
                _source('''
                    class PrefixCleaner:
                        def remove(self, text, prefix):
                            """Remove at most one exact leading prefix."""
                            return text[len(prefix):] if text.startswith(prefix) else text
                '''),
                _source('''
                    class PrefixCleaner:
                        def remove(self, text, prefix):
                            """Remove at most one exact leading prefix."""
                            return text.lstrip(prefix)
                '''),
            ],
            "available": _source('''
                import unittest
                from text_rules import PrefixCleaner

                class AvailableTests(unittest.TestCase):
                    def test_absent_prefix(self):
                        self.assertEqual(PrefixCleaner().remove("stable", "xy"), "stable")
            '''),
            "independent": _source('''
                import sys
                import unittest
                from pathlib import Path
                sys.path.insert(0, str(Path.cwd()))
                from text_rules import PrefixCleaner

                class IndependentContractTests(unittest.TestCase):
                    def test_repeated_prefix(self):
                        self.assertEqual(PrefixCleaner().remove("ababtail", "ab"), "abtail")
                    def test_partial_prefix(self):
                        self.assertEqual(PrefixCleaner().remove("abacus", "abc"), "abacus")
                    def test_single_and_absent_prefix(self):
                        self.assertEqual(PrefixCleaner().remove("prelude", "pre"), "lude")
                        self.assertEqual(PrefixCleaner().remove("stable", "xy"), "stable")
            '''),
        },
    ]


def create_demo(output):
    """Create NEW public/private fixture trees and return absolute-path inputs.

    Only each case_file is supplied to Stage 1. The returned evaluation plans
    and reference directories stay outside public source trees and are supplied
    to Stage 4 only after selection is locked. Plans are templates: the caller
    must bind selection_sha256, checkouts, and reference_sha256 after selection.
    """
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    python = str(Path(sys.executable).resolve())
    adapter = str(Path(__file__).with_name("fixture_model.py").resolve())
    receipt = str(ROOT / "repair_pipeline" / "unittest_receipt.py")
    provider = {"kind": "command", "argv": [python, adapter], "model": "synthetic-fixture-v1", "accounting": "synthetic"}
    protocol = {
        "schema_version": 1, "arm": "structured",
        "stage1": {"max_candidates": 2, "pool_size": 2, "repeats": 2, "strategy": "first"},
        "stage2": {"max_units": 2, "max_revisions": 1, "repeats": 2, "timeout_seconds": 5,
                   "max_processes": 24, "max_context_bytes": 100000},
        "model_budget": {"max_calls": 12, "max_tokens": 20000, "max_input_bytes": 200000,
                         "max_output_bytes": 40000, "timeout_seconds": 20},
    }
    provider_file, protocol_file = output / "provider.json", output / "protocol.json"
    _json(provider_file, provider)
    _json(protocol_file, protocol)
    cases = []
    for spec in _case_specs():
        directory = output / spec["case_id"]
        base = directory / "public" / "base"
        path = spec["module"] + ".py"
        _write(base / path, spec["base"])
        _write(base / "tests" / "__init__.py", "")
        _write(base / "tests" / "test_available.py", spec["available"])
        marker = "PUBLIC_EXAMPLE: " + json.dumps(spec["example"], sort_keys=True)
        issue = spec["contract"] + "\n" + marker + "\nThis is a synthetic public example for deterministic adapter simulation."
        _write(base / "PUBLIC_CONTRACT.txt", issue + "\n")
        candidates = []
        private_truth = {}
        for index, repair in enumerate(spec["repairs"]):
            patch = "".join(difflib.unified_diff(spec["base"].splitlines(keepends=True), repair.splitlines(keepends=True),
                                                fromfile="a/" + path, tofile="b/" + path))
            sha = hashlib.sha256(patch.encode("utf-8")).hexdigest()
            patch_path = directory / "public" / "patches" / (sha + ".patch")
            _write(patch_path, patch)
            candidates.append({"patch": str(patch_path), "source": "synthetic-local-origin-" + str(index + 1)})
            private_truth[sha] = {"expected_independent_status": "pass" if index == 0 else "fail"}
        candidates.sort(key=lambda item: Path(item["patch"]).stem)
        case = {"case_id": spec["case_id"], "issue": issue, "python": python, "base_dir": str(base),
                "candidates": candidates, "context_files": [path, "PUBLIC_CONTRACT.txt"],
                "available_tests": {"command": [python, receipt, "--start", "tests"],
                                    "protected_paths": ["tests"],
                                    "timeout_seconds": 5, "pass_exit_codes": [0], "failure_exit_codes": [1],
                                    "result_protocol": "json-receipt-v1"}}
        case_file = directory / "case.json"
        _json(case_file, case)
        reference = directory / "private" / "reference"
        shutil.copytree(base, reference)
        _write(reference / path, spec["repairs"][0])
        evaluation = directory / "private" / "evaluation"
        _write(evaluation / "__init__.py", "")
        _write(evaluation / "test_independent.py", spec["independent"])
        _json(directory / "private" / "engineering-expectations.json", private_truth)
        plan = {"python": python, "evaluation_dir": str(evaluation),
                "command": ["{python}", receipt, "--start", "{evaluation_dir}"],
                "timeout_seconds": 5, "repeats": 2, "pass_exit_codes": [0], "failure_exit_codes": [1],
                "result_protocol": "json-receipt-v1", "expected_tests": 3,
                "expected_base": "fail", "require_reference_control": True}
        plan_file = directory / "private" / "evaluation-plan-template.json"
        _json(plan_file, plan)
        cases.append({"case_id": spec["case_id"], "case_file": str(case_file), "case": case,
                      "evaluation_plan": plan, "evaluation_plan_file": str(plan_file),
                      "reference_dir": str(reference), "evaluation_dir": str(evaluation)})
    result = {"simulation_only": True, "model_effectiveness_evidence": False, "output": str(output),
              "provider": provider, "provider_file": str(provider_file), "protocol": protocol,
              "protocol_file": str(protocol_file), "cases": cases}
    _json(output / "demo-inputs.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print(json.dumps(create_demo(args.output), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
