"""Safety/integrity tests use synthetic files and never launch experiments."""
import hashlib
import json
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch
import warnings
import zipfile

from scripts import build_handoff as handoff


class HandoffTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / "project"
        self.root.mkdir()
        for name in handoff.REQUIRED:
            self.put(name, "{}\n" if name.endswith(".json") else "source\n")
        self.put("RUN_STATUS.json", json.dumps({"experiments_enabled": False, "paid_runs_enabled": False}))
        self.archive = Path(self.temporary.name) / "handoff.zip"

    def put(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        return path

    def build(self):
        return handoff.build(self.root, self.archive)

    def rewrite(self, mutate):
        with zipfile.ZipFile(self.archive) as source:
            entries = [(info, source.read(info.filename)) for info in source.infolist()]
        entries = mutate(entries)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            with zipfile.ZipFile(self.archive, "w") as destination:
                for info, content in entries:
                    destination.writestr(info, content)

    def test_allowlist_preserves_bytes_and_does_not_traverse_private_trees(self):
        selected = "experiments/004-midterm-pilot/generation/psf__requests-5414/ordinary/final_tests.py"
        self.put(selected, "def test_example():\n    assert True\n")
        self.put(".gitignore", "__pycache__/\n")
        self.put("data/public/psf__requests-5414/issue.json", '{"issue": "public"}\n')
        for name in [".env", "sources/private/secret.json", "work/secret.txt", "data/evaluator_only/gold.json",
                     "experiments/004-midterm-pilot/generation/psf__requests-5414/ordinary/stage1/run/events.jsonl",
                     "experiments/004-midterm-pilot/generation/psf__requests-5414/ordinary/stage1/run/metadata.json",
                     "experiments/004-midterm-pilot/artifacts/psf__requests-5414/native-work/raw.json", "existing.zip"]:
            self.put(name, "PRIVATE")
        before = (self.root / selected).read_bytes()
        self.build()
        with zipfile.ZipFile(self.archive) as archive:
            self.assertEqual(archive.read(selected), before)
            self.assertEqual(archive.read(".gitignore"), b"__pycache__/\n")
            self.assertFalse(any(b"PRIVATE" in archive.read(n) for n in archive.namelist()))
            manifest = json.loads(archive.read(handoff.MANIFEST))
            self.assertNotIn(str(self.root), json.dumps(manifest))
            self.assertEqual(next(x for x in manifest["files"] if x["path"] == selected)["sha256"], hashlib.sha256(before).hexdigest())
        self.assertEqual((self.root / selected).read_bytes(), before)

    def test_pipeline_v2_includes_named_sources_and_optional_summaries_only(self):
        optional = [handoff.DEVELOPMENT_DIRECTORY + "/" + name for name in handoff.DEVELOPMENT_FILES]
        for name in optional:
            self.put(name, "{}\n" if name.endswith(".json") else "synthetic engineering summary\n")
        excluded = [
            "repair_pipeline/private.py", "repair_pipeline/private/test_secret.py",
            "repair_pipeline/prompts/live-request.txt", "repair_pipeline/events.jsonl",
            "repair_pipeline/stage1_candidates/extra.py", "repair_pipeline/stage4_evaluation/private/gold.py",
            "examples/pipeline/private/test_reserved.py", "examples/pipeline/generated-run/test.py",
            "examples/pipeline/response.json", "examples/pipeline/another_fixture.py",
            "configs/pipeline/provider.live.json", "configs/pipeline/private.json",
            "development/006-modular-method/provider/events.jsonl",
            "development/006-modular-method/raw-response.json",
            "development/006-modular-method/private/reference.py",
            "experiments/005-requests6028-structured/contrast-records.json",
        ]
        for name in excluded:
            self.put(name, "PRIVATE-PIPELINE-DATA")
            self.assertFalse(handoff.allowed(name), name)
        for name in handoff.PIPELINE_REQUIRED | set(optional):
            self.assertTrue(handoff.allowed(name), name)
        with patch.object(Path, "rglob", side_effect=AssertionError("Do not recursively discover project files")):
            report = self.build()
        self.assertEqual(report["policy"], "patch-diff-source-public-evidence-v2")
        with zipfile.ZipFile(self.archive) as archive:
            names = set(archive.namelist())
            self.assertTrue(handoff.PIPELINE_REQUIRED <= names)
            self.assertTrue(set(optional) <= names)
            self.assertFalse(set(excluded) & names)
            self.assertFalse(any(b"PRIVATE-PIPELINE-DATA" in archive.read(name) for name in names))

    def test_pipeline_core_module_adapter_prompt_and_fixture_are_required(self):
        for name in ("repair_pipeline/pipeline.py", "repair_pipeline/codex_adapter.py",
                     "repair_pipeline/stage2_differences/schemas.py", "repair_pipeline/probe_worker.py",
                     "repair_pipeline/prompts/review.txt", "examples/pipeline/create_demo.py",
                     "examples/pipeline/fixture_model.py", "configs/pipeline/protocol.json"):
            with self.subTest(name=name):
                path = self.root / name
                original = path.read_bytes()
                path.unlink()
                with self.assertRaises(handoff.HandoffError):
                    self.build()
                self.assertFalse(self.archive.exists())
                path.write_bytes(original)

    def test_pipeline_core_cannot_be_removed_from_archive_and_manifest(self):
        self.build()
        original = self.archive.read_bytes()
        for removed in ("repair_pipeline/execution.py", "repair_pipeline/codex_adapter.py", "examples/pipeline/fixture_model.py"):
            def remove(entries):
                revised = []
                for info, content in entries:
                    if info.filename == removed:
                        continue
                    if info.filename == handoff.MANIFEST:
                        manifest = json.loads(content)
                        manifest["files"] = [record for record in manifest["files"] if record["path"] != removed]
                        content = json.dumps(manifest).encode()
                    revised.append((info, content))
                return revised
            with self.subTest(name=removed):
                self.archive.write_bytes(original)
                self.rewrite(remove)
                with self.assertRaises(handoff.HandoffError):
                    handoff.verify(self.archive)

    def test_new_fixed_directory_parent_symlink_is_rejected(self):
        original = self.root / "examples"
        relocated = self.root.parent / "outside-examples"
        original.rename(relocated)
        original.symlink_to(relocated, target_is_directory=True)
        with self.assertRaises(handoff.HandoffError):
            self.build()
        self.assertFalse(self.archive.exists())

    def test_deterministic_build_and_existing_output_protection(self):
        self.build()
        second = self.archive.with_name("second.zip")
        handoff.build(self.root, second)
        self.assertEqual(self.archive.read_bytes(), second.read_bytes())
        with self.assertRaises(handoff.HandoffError):
            self.build()

    def test_missing_required_file_fails_without_publishing(self):
        (self.root / "HANDOFF.txt").unlink()
        with self.assertRaises(handoff.HandoffError):
            self.build()
        self.assertFalse(self.archive.exists())

    def test_missing_core_code_test_fixture_or_summary_is_rejected(self):
        for name in ["scripts/evaluate_native.py", "tests/test_native_evaluator.py",
                     "experiments/003-harness-correction/ordinary/final_tests.py",
                     "experiments/004-midterm-pilot/results-summary.json",
                     "experiments/004-midterm-pilot/artifacts/psf__requests-6028/native-evaluation-attempt1.json"]:
            with self.subTest(name=name):
                path = self.root / name
                original = path.read_bytes()
                path.unlink()
                with self.assertRaises(handoff.HandoffError):
                    self.build()
                self.assertFalse(self.archive.exists())
                path.write_bytes(original)

    def test_required_core_file_cannot_be_removed_from_manifest(self):
        self.build()
        name = "scripts/selection.py"

        def remove(entries):
            revised = []
            for info, content in entries:
                if info.filename == name:
                    continue
                if info.filename == handoff.MANIFEST:
                    manifest = json.loads(content)
                    manifest["files"] = [r for r in manifest["files"] if r["path"] != name]
                    content = json.dumps(manifest).encode()
                revised.append((info, content))
            return revised

        self.rewrite(remove)
        with self.assertRaises(handoff.HandoffError):
            handoff.verify(self.archive)

    def test_enabled_runs_and_sensitive_identifiers_fail(self):
        for value in [{"experiments_enabled": True, "paid_runs_enabled": False},
                      {"experiments_enabled": False},
                      {"experiments_enabled": False, "paid_runs_enabled": False, "thread_id": "private"}]:
            self.put("RUN_STATUS.json", json.dumps(value))
            with self.assertRaises(handoff.HandoffError):
                self.build()
            self.assertFalse(self.archive.exists())

    def test_symlink_source_or_parent_is_rejected(self):
        target = self.put("outside.py", "private")
        (self.root / "scripts" / "bad.py").symlink_to(target)
        with self.assertRaises(handoff.HandoffError):
            self.build()
        (self.root / "scripts" / "bad.py").unlink()
        (self.root / "data").symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(handoff.HandoffError):
            self.build()

    def test_changed_missing_and_extra_members_are_rejected(self):
        self.build()
        original = self.archive.read_bytes()
        mutations = [
            lambda entries: [(i, b"altered" if i.filename == "README.md" else b) for i, b in entries],
            lambda entries: [(i, b) for i, b in entries if i.filename != "README.md"],
            lambda entries: entries + [(handoff._zip_info("scripts/unlisted.py"), b"extra")],
        ]
        for mutate in mutations:
            self.archive.write_bytes(original)
            self.rewrite(mutate)
            with self.assertRaises(handoff.HandoffError):
                handoff.verify(self.archive)

    def test_duplicate_traversal_hidden_and_symlink_members_are_rejected(self):
        self.build()
        original = self.archive.read_bytes()
        symlink = handoff._zip_info("scripts/link.py")
        symlink.external_attr = (stat.S_IFLNK | 0o777) << 16
        for info in [handoff._zip_info("README.md"), handoff._zip_info("../escape.py"),
                     handoff._zip_info("scripts/.secret.py"), symlink]:
            self.archive.write_bytes(original)
            self.rewrite(lambda entries: entries + [(info, b"bad")])
            with self.assertRaises(handoff.HandoffError):
                handoff.verify(self.archive)

    def test_empty_dot_and_control_character_paths_raise_handoff_error(self):
        for name in ["", ".", "./", "scripts/../README.md", "scripts/name\x00.py",
                     "scripts/name\n.py", "scripts/name\t.py", "scripts/name\x7f.py"]:
            with self.subTest(name=name), self.assertRaises(handoff.HandoffError):
                handoff.allowed(name)
        self.build()
        original = self.archive.read_bytes()
        for name in [".", "./", "scripts/name\x01.py", "scripts/name\x7f.py"]:
            with self.subTest(archive_name=name):
                self.archive.write_bytes(original)
                self.rewrite(lambda entries: entries + [(handoff._zip_info(name), b"bad")])
                with self.assertRaises(handoff.HandoffError):
                    handoff.verify(self.archive)

    def test_manifest_must_match_policy_and_have_unique_json_keys(self):
        self.build()
        original = self.archive.read_bytes()
        for payload in [b'{"files": [], "files": []}', json.dumps({**handoff._manifest([]), "policy": "anything"}).encode()]:
            self.archive.write_bytes(original)
            self.rewrite(lambda entries: [(i, payload if i.filename == handoff.MANIFEST else b) for i, b in entries])
            with self.assertRaises(handoff.HandoffError):
                handoff.verify(self.archive)


if __name__ == "__main__":
    unittest.main()
