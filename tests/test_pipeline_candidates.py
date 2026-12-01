"""Synthetic engineering checks; no model calls or benchmark cases."""

import difflib
import json
from pathlib import Path
import sys
import tempfile
import unittest

from repair_pipeline.stage1_candidates import prepare


PASS = "import json; print(json.dumps({'evaluation_status':'pass','tests_executed':1,'failures':0,'errors':0,'skipped':0}))"


class CandidatePreparationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.base = self.root / "source"
        self.base.mkdir()
        self.write("available_tests/test_contract.py", "def test_contract():\n    assert 1 == 1\n")
        self.patch_number = 0
        self.output_number = 0

    def write(self, path, source):
        target = self.base / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source)

    def patch(self, changes, source="local-fixture"):
        text = ""
        for path, after in changes.items():
            target = self.base / path
            before = target.read_text() if target.exists() else ""
            text += "".join(difflib.unified_diff(before.splitlines(True), (after or "").splitlines(True),
                                                fromfile="a/" + path if target.exists() else "/dev/null",
                                                tofile="b/" + path if after is not None else "/dev/null"))
        self.patch_number += 1
        path = self.root / (str(self.patch_number) + ".patch")
        path.write_text(text)
        return {"patch": str(path), "source": source}

    def case(self, patches, code=PASS, **updates):
        return {"case_id": "synthetic-case", "issue": "Synthetic public contract.",
                "base_dir": str(self.base), "python": sys.executable,
                "candidates": patches, "context_files": [],
                "available_tests": {"command": ["{python}", "-c", code],
                                    "timeout_seconds": 3, "pass_exit_codes": [0],
                                    "failure_exit_codes": [1], "result_protocol": "json-receipt-v1",
                                    "protected_paths": ["available_tests"]},
                **updates}

    def run_stage(self, case, **config):
        self.output_number += 1
        output = self.root / ("stage1-" + str(self.output_number))
        result = prepare(case, output, {"max_candidates": 12, "pool_size": 2, **config})
        self.assertEqual(result, json.loads((output / "manifest.json").read_text()))
        return result

    def two_patches(self):
        self.write("simple.py", "def value():\n    return 1\n")
        return [self.patch({"simple.py": "def value():\n    return " + str(n) + "\n"}) for n in (2, 3)]

    def test_top_level_units_hash_order_provenance_and_fresh_repeats(self):
        patches = self.two_patches()
        duplicate = {**patches[0], "source": "second-local-origin"}
        self.write("README.txt", "Public original context.\n")
        self.write(".git/internal", "excluded\n")
        self.write("__pycache__/cache", "excluded\n")
        self.write(".venv/internal", "excluded\n")
        code = ("import json; from pathlib import Path; import simple; "
                "assert not Path('test-state').exists(); Path('test-state').write_text('seen'); "
                "assert simple.value() in (1, 2, 3); "
                "print(json.dumps({'evaluation_status':'pass','tests_executed':2,'failures':0,'errors':0,'skipped':0}))")
        case = self.case([duplicate, patches[1], patches[0]], code, context_files=["README.txt"])
        result = self.run_stage(case)
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["source_manifest"]["collection"], "local-origin")
        self.assertEqual(result["source_manifest"]["inputs"][-1]["reason"], "duplicate_patch_sha256")
        self.assertEqual([x["sha256"] for x in result["candidates"]], sorted(x["sha256"] for x in result["candidates"]))
        self.assertEqual(result["selection"]["candidate_ids"], result["selection"]["baseline_candidate_ids"])
        self.assertEqual(result["hunk_accounting"]["total_hunks"], 2)
        self.assertEqual(result["hunk_accounting"]["assigned_hunks"], 2)
        self.assertEqual(len(result["inventory"]), 1)
        unit = result["inventory"][0]
        self.assertEqual(unit["qualified_name"], "value")
        self.assertEqual(unit["base"]["witness_lines"], [2])
        self.assertEqual(unit["base"]["source"], "def value():\n    return 1\n")
        for candidate in result["candidates"]:
            self.assertFalse((Path(candidate["checkout"]) / "test-state").exists())
            self.assertFalse((Path(candidate["checkout"]) / ".git").exists())
            alternative = unit["alternatives"][candidate["candidate_id"]]
            self.assertEqual(alternative["changed_lines"], [2])
            self.assertEqual(alternative["witness_lines"], [2])
            self.assertEqual(len(alternative["hunks"]), 1)
        self.assertEqual({c["id"] for c in result["public_context"]}, {"issue", "source:simple.py", "source:README.txt"})
        reversed_result = self.run_stage({**case, "candidates": list(reversed(patches))})
        self.assertEqual(result["selection"]["candidate_ids"], reversed_result["selection"]["candidate_ids"])
        self.assertEqual((self.base / "simple.py").read_text(), "def value():\n    return 1\n")

    def test_package_methods_and_lexical_jaccard_selection(self):
        self.write("pkg/__init__.py", "")
        source = "class Box:\n    def value(self):\n        return 1\n"
        self.write("pkg/model.py", source)
        self.write("other.py", "async def calculate():\n    return 1\n")
        patches = [self.patch({"pkg/model.py": source.replace("return 1", "return " + str(n))}) for n in (2, 3)]
        patches.append(self.patch({"other.py": "async def calculate():\n    return 4\n"}))
        result = self.run_stage(self.case(patches), strategy="change_jaccard")
        self.assertEqual(result["status"], "ready")
        self.assertEqual(len(result["selection"]["baseline_candidate_ids"]), 2)
        self.assertEqual(len(result["selection"]["candidate_ids"]), 2)
        self.assertIn("not semantic", result["selection"]["measure"])
        self.assertEqual({unit["qualified_name"] for unit in result["inventory"]}, {"Box.value", "calculate"})
        for unit in result["inventory"]:
            self.assertEqual(len(unit["alternatives"]), 2)
            unchanged = [alt for alt in unit["alternatives"].values() if not alt["hunks"]]
            self.assertEqual(len(unchanged), 1)
            self.assertEqual(unchanged[0]["source"], unit["base"]["source"])

    def test_insert_delete_and_rename_are_explicit_and_all_hunks_retained(self):
        original = "def old():\n    return 1\n\n\ndef keep():\n    return 9\n"
        self.write("module.py", original)
        self.write("extra.py", "ENABLED = True\n")
        patches = [
            self.patch({"module.py": original.replace("def old()", "def renamed()"), "new.py": "def added():\n    return 3\n"}),
            self.patch({"module.py": "\n\ndef keep():\n    return 9\n", "extra.py": None}),
        ]
        result = self.run_stage(self.case(patches))
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["hunk_accounting"]["total_hunks"], 4)
        self.assertEqual(result["hunk_accounting"]["assigned_hunks"], 4)
        self.assertTrue(result["hunk_accounting"]["unresolved_hunks"])
        old = next(unit for unit in result["inventory"] if unit["qualified_name"] == "old")
        self.assertEqual(old["mapping_status"], "unresolved")
        self.assertTrue(all(alt["source"] is None for alt in old["alternatives"].values()))
        raw_hunks = [hunk for unit in result["inventory"] for alt in unit["alternatives"].values() for hunk in alt["hunks"]]
        self.assertEqual(len({hunk["hunk_id"] for hunk in raw_hunks}), 4)
        self.assertTrue(all("old_count" in hunk and "raw" in hunk and "metadata" in hunk for hunk in raw_hunks))
        removed = [alt for unit in result["inventory"] for alt in unit["alternatives"].values()
                   if alt["hunks"] and not alt["changed_lines"]]
        self.assertTrue(removed)
        self.assertTrue(all(alt["removed_base_lines"] for alt in removed))

    def test_failed_and_unknown_candidates_have_distinct_exclusions(self):
        patches = self.two_patches()
        patches.append(self.patch({"simple.py": "def value():\n    return 99\n"}))
        patches.append(self.patch({"simple.py": "def value():\n    return 88\n"}))
        code = ("import simple, json, sys; value = simple.value(); "
                "print(json.dumps({'evaluation_status':'fail' if value == 99 else 'pass','tests_executed':1,"
                "'failures':int(value == 99),'errors':0,'skipped':0})); "
                "sys.exit(1 if value == 99 else 2 if value == 88 else 0)")
        result = self.run_stage(self.case(patches, code))
        self.assertEqual(result["status"], "ready")
        reasons = {record.get("reason") for record in result["source_manifest"]["inputs"]}
        self.assertIn("available_tests_fail", reasons)
        self.assertIn("available_tests_unknown", reasons)
        unknown = next(item for item in result["screening"] if item.get("reason") == "available_tests_unknown")
        self.assertTrue(all(run["reason"] == "receipt_exit_code_mismatch" for run in unknown["available_tests"]["runs"]))

    def test_base_failure_allowed_but_missing_receipt_and_timeouts_stop(self):
        patches = self.two_patches()
        code = ("import simple, json, sys; failed = simple.value() == 1; "
                "print(json.dumps({'evaluation_status':'fail' if failed else 'pass','tests_executed':1,"
                "'failures':int(failed),'errors':0,'skipped':0})); "
                "sys.exit(int(failed))")
        result = self.run_stage(self.case(patches, code))
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["base_tests"]["classification"], "fail")
        for code in ("raise ImportError('environment error')", "print('no receipt')", "import time; time.sleep(2)"):
            case = self.case(patches, code)
            case["available_tests"]["timeout_seconds"] = 0.1
            with self.subTest(code=code):
                result = self.run_stage(case)
                self.assertEqual(result["stop_reason"], "base_available_tests_unknown")
                self.assertEqual(result["base_tests"]["classification"], "unknown")

    def test_cap_invalid_patch_and_insufficient_pool_are_recorded(self):
        patches = self.two_patches()
        patches.append(self.patch({"simple.py": "def value():\n    return 4\n"}))
        result = self.run_stage(self.case(patches), max_candidates=2)
        self.assertEqual(result["status"], "ready")
        self.assertEqual(sum(item.get("reason") == "max_candidates_screen_cap"
                             for item in result["source_manifest"]["inputs"]), 1)
        bad = self.root / "bad.patch"
        bad.write_text("--- a/simple.py\n+++ b/simple.py\n@@ -1,2 +1,2 @@\n def value():\n-    return 7\n+    return 4\n")
        result = self.run_stage(self.case([patches[0], {"patch": str(bad), "source": "bad-local"}]))
        self.assertEqual(result["stop_reason"], "insufficient_available_test_passing_candidates")
        rejected = next(item for item in result["screening"] if item["status"] == "excluded")
        self.assertEqual(rejected["detail"], "patch_apply_check_failed")

    def test_missing_error_counters_and_errors_skips_are_unknown(self):
        patches = self.two_patches()
        receipts = [{"evaluation_status": "pass", "tests_executed": 1},
                    {"evaluation_status": "pass", "tests_executed": [], "failures": 0, "errors": 0, "skipped": 0},
                    {"evaluation_status": "pass", "tests_executed": 1, "failures": 0, "errors": 1, "skipped": 0},
                    {"evaluation_status": "pass", "tests_executed": 1, "failures": 0, "errors": 0, "skipped": 1}]
        for receipt in receipts:
            with self.subTest(receipt=receipt):
                result = self.run_stage(self.case(patches, "print(" + repr(json.dumps(receipt)) + ")"))
                self.assertEqual(result["stop_reason"], "base_available_tests_unknown")
                self.assertEqual(result["base_tests"]["classification"], "unknown")

    def test_candidate_cannot_pass_by_collecting_fewer_tests(self):
        patches = self.two_patches()
        code = ("import simple,json; count=1 if simple.value()==2 else 2; "
                "print(json.dumps({'evaluation_status':'pass','tests_executed':count,"
                "'failures':0,'errors':0,'skipped':0}))")
        result = self.run_stage(self.case(patches, code))
        self.assertEqual(result["status"], "stopped")
        rejected = next(item for item in result["screening"] if item.get("reason") == "available_tests_unknown")
        self.assertTrue(all(run["reason"] == "unexpected_test_count" for run in rejected["available_tests"]["runs"]))
        self.assertEqual(result["screening_test_count"]["expected_tests"], 2)

    def test_noisy_available_test_is_bounded_unknown_and_retains_log_tail(self):
        patches = self.two_patches()
        for stream in ("stdout", "stderr"):
            code = "import sys; sys." + stream + ".write('x' * (2 * 1024 * 1024)); sys." + stream + ".flush()"
            with self.subTest(stream=stream):
                result = self.run_stage(self.case(patches, code))
                self.assertEqual(result["stop_reason"], "base_available_tests_unknown")
                for run in result["base_tests"]["runs"]:
                    self.assertEqual(run["reason"], "output_limit")
                    self.assertTrue(run["output_limit"])
                    self.assertTrue(run[stream + "_truncated"])
                    self.assertLessEqual(len(run[stream]), 65536)
                    self.assertGreater(run[stream + "_bytes"], 1024 * 1024)

    def test_symlinks_and_copy_and_context_budgets_fail_closed(self):
        patches = self.two_patches()
        result = self.run_stage(self.case(patches), max_copy_bytes=1)
        self.assertIn("base_copy_rejected", result["stop_reason"])
        result = self.run_stage(self.case(patches), max_context_bytes=1)
        self.assertEqual(result["stop_reason"], "public_context_byte_budget_exceeded")
        self.assertEqual(result["public_context"], [])
        (self.base / "linked.py").symlink_to(self.base / "simple.py")
        result = self.run_stage(self.case(patches))
        self.assertIn("non-regular file", result["stop_reason"])

    def test_new_function_mixed_hunk_is_unresolved_and_git_pointer_is_skipped(self):
        patches = self.two_patches()
        (self.base / ".git").write_text("gitdir: /unavailable/external/checkout\n")
        (self.base / "empty-data").mkdir()
        patches[1] = self.patch({"simple.py": "def value():\n    return 3\n\ndef added():\n    return 4\n"})
        result = self.run_stage(self.case(patches))
        self.assertEqual(result["status"], "ready")
        module = next(unit for unit in result["inventory"] if unit["qualified_name"] == "<module>")
        self.assertEqual(module["mapping_status"], "unresolved")
        self.assertIn("added_function_without_base_anchor", [x["reason"] for x in module["unresolved"]])
        for candidate in result["candidates"]:
            self.assertFalse((Path(candidate["checkout"]) / ".git").exists())
            self.assertTrue((Path(candidate["checkout"]) / "empty-data").is_dir())

    def test_invalid_config_and_paths_raise_before_output_creation(self):
        patches = self.two_patches()
        case = self.case(patches)
        for config in ({"pool_size": 1}, {"repeats": 1}, {"strategy": "semantic"}):
            output = self.root / "uncreated"
            with self.subTest(config=config), self.assertRaises(ValueError):
                prepare(case, output, config)
            self.assertFalse(output.exists())
        with self.assertRaises(ValueError):
            prepare({**case, "context_files": ["../outside.py"]}, self.root / "uncreated", {})
        with self.assertRaises(ValueError):
            prepare(case, self.base / "recursive-output", {})
        with self.assertRaises(ValueError):
            prepare(case, self.base, {})

    def test_available_test_paths_are_explicitly_required(self):
        case = self.case(self.two_patches())
        for paths in (None, [], ["missing-tests"], ["../outside"]):
            available = dict(case["available_tests"])
            if paths is None:
                available.pop("protected_paths")
            else:
                available["protected_paths"] = paths
            with self.subTest(paths=paths), self.assertRaises(ValueError):
                prepare({**case, "available_tests": available}, self.root / "uncreated", {})
            self.assertFalse((self.root / "uncreated").exists())

    def test_candidates_cannot_modify_add_or_delete_protected_tests(self):
        patches = self.two_patches()
        patches.extend([
            self.patch({"available_tests/test_contract.py": "def test_contract():\n    assert True\n"}),
            self.patch({"available_tests/test_injected.py": "def test_injected():\n    assert True\n"}),
            self.patch({"available_tests/test_contract.py": None}),
        ])
        result = self.run_stage(self.case(patches))
        self.assertEqual(result["status"], "ready")
        rejected = [item for item in result["screening"] if item.get("reason") == "protected_available_tests_changed"]
        self.assertEqual(len(rejected), 3)
        self.assertTrue(all("available_tests" not in item for item in rejected))
        self.assertEqual(result["available_test_protection"]["declared_paths"], ["available_tests"])
        self.assertIn("available_tests/test_contract.py", result["available_test_protection"]["base_snapshot"])

    def test_checkout_driver_is_implicitly_protected_and_external_files_fingerprinted(self):
        patches = self.two_patches()
        self.write("driver.py", PASS + "\n")
        patches.append(self.patch({"driver.py": PASS + "\n# altered adapter\n"}))
        case = self.case(patches)
        case["available_tests"]["command"] = ["{python}", "{checkout}/driver.py"]
        result = self.run_stage(case)
        self.assertEqual(result["status"], "ready")
        self.assertIn("driver.py", result["available_test_protection"]["effective_paths"])
        rejected = [item for item in result["screening"] if item.get("reason") == "protected_available_tests_changed"]
        self.assertEqual(len(rejected), 1)
        self.assertIn(str(Path(sys.executable).resolve()), result["available_test_driver_sha256"])
        self.assertIn(str((self.base / "driver.py").resolve()), result["available_test_driver_sha256"])
        self.assertTrue(all(len(value) == 64 for value in result["available_test_driver_sha256"].values()))

    def test_test_and_source_mutation_during_execution_are_unknown(self):
        patches = self.two_patches()
        for path, reason in (("available_tests/test_contract.py", "protected_available_tests_changed"),
                             ("simple.py", "checkout_source_changed_during_tests")):
            original = (self.base / path).read_text()
            code = "from pathlib import Path; Path(" + repr(path) + ").write_text('changed source'); " + PASS
            with self.subTest(path=path):
                result = self.run_stage(self.case(patches, code))
                self.assertEqual(result["stop_reason"], "base_available_tests_unknown")
                self.assertTrue(all(run["reason"] == reason for run in result["base_tests"]["runs"]))
                self.assertEqual((self.base / path).read_text(), original)

    def test_external_adapter_mutation_is_unknown_and_stops_next_repeat(self):
        patches = self.two_patches()
        driver = self.root / "external_adapter.py"
        driver.write_text("from pathlib import Path\np=Path(__file__)\np.write_text(p.read_text()+'\\n# changed')\n" + PASS + "\n")
        case = self.case(patches)
        case["available_tests"]["command"] = ["{python}", str(driver)]
        result = self.run_stage(case)
        self.assertEqual(result["stop_reason"], "base_available_tests_unknown")
        self.assertIn(str(driver), result["available_test_driver_sha256"])
        first, second = result["base_tests"]["runs"]
        self.assertEqual(first["reason"], "available_test_driver_changed")
        self.assertEqual(second["reason"], "available_test_driver_changed")
        self.assertTrue(first["process_started"])
        self.assertFalse(second["process_started"])

    def test_literal_original_tree_driver_paths_and_flag_paths_are_rejected(self):
        patches = self.two_patches()
        self.write("driver.py", PASS + "\n")
        for argument in (str(self.base / "driver.py"), "--driver=" + str(self.base / "driver.py")):
            case = self.case(patches)
            case["available_tests"]["command"] = ["{python}", argument]
            with self.subTest(argument=argument), self.assertRaisesRegex(ValueError, "must use \\{checkout\\}"):
                prepare(case, self.root / "uncreated", {})
            self.assertFalse((self.root / "uncreated").exists())

    def test_candidate_runtime_test_mutation_stays_unknown(self):
        patches = self.two_patches()
        patches.append(self.patch({"simple.py": "def value():\n    from pathlib import Path\n"
                                    "    Path('available_tests/test_contract.py').write_text('assert True\\n')\n"
                                    "    return 2\n"}))
        case = self.case(patches, "import simple; simple.value(); " + PASS)
        result = self.run_stage(case)
        self.assertEqual(result["status"], "ready")
        rejected = next(item for item in result["screening"] if item.get("reason") == "available_tests_unknown")
        self.assertTrue(all(run["reason"] == "protected_available_tests_changed" for run in rejected["available_tests"]["runs"]))


if __name__ == "__main__":
    unittest.main()
