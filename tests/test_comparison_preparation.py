"""Synthetic pinning and input-boundary checks, without benchmark execution."""
import copy
import hashlib
import json
from pathlib import Path
import tarfile
import tempfile
import unittest

from repair_comparison.preparation import prepare, public_path, validate_archive, validate_source_manifest


class PreparationBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.base = self.root / 'base'; self.base.mkdir()
        (self.base / 'module.py').write_text('def answer():\n    return 42\n')
        (self.base / 'test_module.py').write_text('def test_answer():\n    assert True\n')
        (self.base / 'pytest.ini').write_text('[pytest]\n')
        (self.base / 'conftest.py').write_text('# synthetic fixture\n')
        self.archive = self.root / 'base.tar.gz'
        with tarfile.open(self.archive, 'w:gz') as tar: tar.add(self.base, arcname='synthetic-base')
        self.case = {'issue_id': 'synthetic', 'base_dir': str(self.base), 'base_commit': 'synthetic-fixture',
                     'archive': {'path': str(self.archive), 'sha256': hashlib.sha256(self.archive.read_bytes()).hexdigest()},
                     'protected_paths': ['test_module.py'], 'visible_nodes': ['test_module.py::test_answer'],
                     'context_files': ['module.py']}

    def tearDown(self): self.temp.cleanup()

    def test_exact_original_archive_hashes_match(self):
        base, protected = validate_source_manifest(self.case)
        pin = validate_archive(self.case, base, protected)
        self.assertIn('module.py', pin['checked_files'])
        self.assertIn('pytest.ini', pin['checked_files'])
        self.assertIn('conftest.py', protected)

    def test_changed_python_file_rejected(self):
        (self.base / 'module.py').write_text('modified')
        base, protected = validate_source_manifest(self.case)
        with self.assertRaisesRegex(ValueError, 'Original/archive mismatch'): validate_archive(self.case, base, protected)

    def test_extra_python_file_rejected(self):
        (self.base / 'new.py').write_text('new')
        base, protected = validate_source_manifest(self.case)
        with self.assertRaisesRegex(ValueError, 'Original/archive mismatch'): validate_archive(self.case, base, protected)

    def test_changed_configuration_rejected(self):
        (self.base / 'pytest.ini').write_text('[pytest]\naddopts = --ignore=test_module.py\n')
        base, protected = validate_source_manifest(self.case)
        with self.assertRaisesRegex(ValueError, 'Original/archive mismatch'): validate_archive(self.case, base, protected)

    def test_context_path_escape_rejected_before_read(self):
        case = copy.deepcopy(self.case); case['context_files'] = ['../evaluator_only/private.txt']
        with self.assertRaisesRegex(ValueError, 'Unsafe or reserved'): validate_source_manifest(case)

    def test_absolute_context_path_rejected(self):
        with self.assertRaises(ValueError): public_path(self.base, '/etc/passwd')

    def test_hidden_tree_rejected(self):
        (self.base / 'evaluator_only').mkdir()
        with self.assertRaisesRegex(ValueError, 'Reserved material'): validate_source_manifest(self.case)

    def test_empty_protected_paths_rejected(self):
        case = dict(self.case, protected_paths=[])
        with self.assertRaisesRegex(ValueError, 'Nonempty'): validate_source_manifest(case)

    def test_unprotected_visible_file_rejected(self):
        case = dict(self.case, protected_paths=['other.py'])
        with self.assertRaisesRegex(ValueError, 'not protected'): validate_source_manifest(case)

    def test_root_symlink_rejected(self):
        link = self.root / 'link'; link.symlink_to(self.base)
        with self.assertRaisesRegex(ValueError, 'symlinked'): validate_source_manifest(dict(self.case, base_dir=str(link)))

    def test_missing_archive_is_explicit_blocker(self):
        case = dict(self.case); case.pop('archive')
        with self.assertRaisesRegex(ValueError, 'archive and checksum required'): validate_archive(case, self.base, ['test_module.py'])

    def test_preparation_failure_is_persisted(self):
        out = self.root / 'attempt'
        case = dict(self.case, protected_paths=[])
        with self.assertRaises(ValueError): prepare(case, out, seed=7)
        status = json.loads((out / 'preparation_status.json').read_text())
        self.assertEqual(status['status'], 'incomplete')
        self.assertFalse(status['eligible'])
        self.assertTrue((out / 'input_case.json').is_file())


if __name__ == '__main__': unittest.main()
