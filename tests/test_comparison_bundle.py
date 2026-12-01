"""Bounded synthetic evidence tests. These are not repair-effectiveness evidence."""
import copy
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import subprocess
import sys
import unittest
import zipfile

from repair_comparison.bundle import export_bundle, verify_bundle, REQUIRED
from repair_comparison.reporting import compute_metrics, generate_report, load_records
from repair_comparison.selection import derive_selection


T0 = '2026-10-29T00:00:00+00:00'
T1 = '2026-10-29T00:00:01+00:00'
T2 = '2026-10-29T00:00:02+00:00'
T3 = '2026-10-29T00:00:03+00:00'


def write(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, sort_keys=True, indent=2) + '\n')


def ledger(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(''.join(json.dumps(r, sort_keys=True) + '\n' for r in rows))


def record(identity, **fields):
    return {'id': identity, 'producer': 'script', 'timestamp': T1,
            'issue_id': 'synthetic', 'condition': 'P', 'repetition': 1, 'run_id': 'run-P', **fields}


def fixture(root):
    source = 'def test_scenario(observe):\n    observe("answer", 42)\n'
    sha = hashlib.sha256(source.encode()).hexdigest()
    test = record('test-record', version_id='test.v1', test_version_id='test.v1',
                  test_sha256=sha, source_sha256=sha, source=source, property_count=1)
    review = record('review', test_version_id='test.v1', test_sha256=sha, verdict='admit', frozen_at=T1)
    rows = [record(f'exec-{candidate}-{repeat}', test_version_id='test.v1', test_sha256=sha,
                   candidate_id=candidate, repeat=repeat, stage='final', status='fail' if candidate == 'a' else 'pass',
                   valid=True, reach_verified=True, observation_verified=True, supported_expectation=True,
                   started_at=T2, ended_at=T2, exit_status=0, timeout=False, stdout='', stderr='')
            for candidate in ('original', 'a', 'b') for repeat in (1, 2)]
    run = record('run-P', candidate_order=['a', 'b'], final_tests=[test], status='complete',
                 started_at=T1, final_suite_frozen_at=T1, selection_frozen_at=T3, calls=0, processes=6,
                 budgets={'max_calls': 8, 'max_processes': 60, 'max_total_tokens': 1000})
    selection = record('selection', **derive_selection(['a', 'b'], [test], [review], rows, run_id='run-P', condition='P'), frozen_at=T3)
    for filename in REQUIRED:
        if filename.endswith('.jsonl'): ledger(root / filename, [])
        else: write(root / filename, {})
    write(root / 'protocol.json', {'frozen_at': T0})
    write(root / 'execution_manifest.json', {'protocol_frozen_at': T0, 'generation_access_ended': True,
        'planned_runs': [{'run_id': 'run-P', 'issue_id': 'synthetic', 'condition': 'P', 'repetition': 1, 'candidate_order': ['a', 'b']}],
        'attempted_runs': ['run-P']})
    write(root / 'runs' / 'run-P' / 'run.json', run)
    ledger(root / 'versions.jsonl', [test])
    ledger(root / 'reviews.jsonl', [review])
    ledger(root / 'raw_runs.jsonl', rows)
    ledger(root / 'selections.jsonl', [selection])
    ledger(root / 'cases.jsonl', [record('case', eligible=True, cohort='synthetic')])
    return test, review, rows, run, selection


def unpack(archive, root):
    with zipfile.ZipFile(archive) as z: z.extractall(root)


def rehash(root):
    path = root / 'bundle_manifest.json'
    manifest = json.loads(path.read_text())
    manifest['files'] = {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
                         for p in sorted(root.rglob('*')) if p.is_file() and p.name not in ('bundle_manifest.json', 'verification_report.json')}
    write(path, manifest)


class SelectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.test, self.review, self.rows, self.run, self.selection = fixture(self.root)

    def tearDown(self): self.temp.cleanup()

    def select(self, rows=None, reviews=None):
        return derive_selection(['a', 'b'], [self.test], reviews or [self.review], rows or self.rows, run_id='run-P', condition='P')

    def test_stable_reviewed_distinction_selects_unique(self):
        result = self.select()
        self.assertEqual(result['selected_candidate'], 'b')
        self.assertFalse(result['used_fallback'])

    def test_unknown_remains_unknown_and_inconclusive(self):
        rows = copy.deepcopy(self.rows); rows[2]['status'] = 'unknown'
        result = self.select(rows)
        self.assertEqual(result['status'], 'inconclusive')
        self.assertNotIn('a', result['rejected'])
        self.assertIsNone(result['recommendation'])
        self.assertEqual(result['administrative_fallback'], 'a')

    def test_invalid_fail_cannot_reject(self):
        rows = copy.deepcopy(self.rows)
        for row in rows:
            if row['candidate_id'] == 'a': row['valid'] = False
        self.assertNotIn('a', self.select(rows)['rejected'])

    def test_review_hash_mismatch_cannot_admit(self):
        review = dict(self.review, test_sha256='0' * 64)
        self.assertEqual(self.select(reviews=[review])['status'], 'inconclusive')

    def test_review_after_execution_is_inconclusive(self):
        self.assertEqual(self.select(reviews=[dict(self.review, frozen_at=T3)])['status'], 'inconclusive')

    def test_duplicate_repeat_is_unknown(self):
        rows = copy.deepcopy(self.rows); rows[-1]['repeat'] = 1
        self.assertEqual(self.select(rows)['status'], 'inconclusive')

    def test_ties_and_empty_use_frozen_order(self):
        rows = [dict(r, status='pass') for r in self.rows]
        self.assertEqual(self.select(rows)['recommendation'], 'a')
        result = derive_selection(['b', 'a'], [], [], [], condition='P')
        self.assertEqual(result['status'], 'no_valid_tests')
        self.assertEqual(result['fallback_recommendation'], 'b')

    def test_original_missing_makes_inconclusive(self):
        rows = [r for r in self.rows if r['candidate_id'] != 'original']
        self.assertEqual(self.select(rows)['status'], 'inconclusive')


class BundleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / 'source'; self.root.mkdir()
        self.test, self.review, self.rows, self.run, self.selection = fixture(self.root)
        self.archive = Path(self.temp.name) / 'review.zip'

    def tearDown(self): self.temp.cleanup()

    def export(self): return export_bundle(self.root, self.archive)

    def changed(self):
        self.export()
        changed = Path(self.temp.name) / 'changed'; unpack(self.archive, changed)
        return changed

    def test_incomplete_bundle_integrity_passes_with_explicit_blockers(self):
        result = self.export()
        self.assertTrue(result['integrity_passed'], result)
        self.assertFalse(result['scientifically_complete'])
        self.assertIn('independent_evaluation_unavailable', result['blockers'])
        self.assertEqual(verify_bundle(self.archive)['exit_status'], 0)
        with zipfile.ZipFile(self.archive) as z:
            self.assertIn('REVIEW_INDEX.txt', z.namelist())
            self.assertIn('report_code/selection.py', z.namelist())
            self.assertTrue(any(n.startswith('per_case_reports/') for n in z.namelist()))

    def test_exported_verifier_runs_without_repository(self):
        self.export()
        extracted = Path(self.temp.name) / 'standalone'; unpack(self.archive, extracted)
        process = subprocess.run([sys.executable, str(extracted / 'verify_export.py'), str(extracted)],
                                 cwd=extracted, env={'PATH': '/usr/bin:/bin'}, capture_output=True, text=True, timeout=15)
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        self.assertTrue(json.loads(process.stdout)['integrity_passed'])
        self.assertFalse(list(extracted.rglob('__pycache__')))

    def test_missing_log_detected_even_after_manifest_rehash(self):
        changed = self.changed()
        rows = copy.deepcopy(self.rows); rows[0]['stdout_path'] = 'missing-stdout.log'
        ledger(changed / 'raw_runs.jsonl', rows); generate_report(changed); rehash(changed)
        result = verify_bundle(changed)
        self.assertTrue(any('missing_execution_log:' in x for x in result['errors']))

    def test_missing_execution_detected(self):
        changed = self.changed()
        ledger(changed / 'raw_runs.jsonl', self.rows[:-1]); generate_report(changed); rehash(changed)
        result = verify_bundle(changed)
        self.assertIn('missing_execution_records:run-P', result['errors'])
        self.assertIn('incorrect_selection:run-P', result['errors'])

    def test_test_hash_mismatch_detected(self):
        changed = self.changed(); rows = copy.deepcopy(self.rows); rows[0]['test_sha256'] = '0' * 64
        ledger(changed / 'raw_runs.jsonl', rows); generate_report(changed); rehash(changed)
        self.assertTrue(any('execution_test_hash_mismatch:' in x for x in verify_bundle(changed)['errors']))

    def test_unknown_as_fail_detected(self):
        changed = self.changed(); rows = copy.deepcopy(self.rows); rows[2]['valid'] = False
        ledger(changed / 'raw_runs.jsonl', rows); generate_report(changed); rehash(changed)
        self.assertTrue(any('unknown_as_fail:' in x for x in verify_bundle(changed)['errors']))

    def test_incorrect_selection_detected(self):
        changed = self.changed(); selection = dict(self.selection, selected_candidate='a', selected='a', recommendation='a')
        ledger(changed / 'selections.jsonl', [selection]); generate_report(changed); rehash(changed)
        self.assertIn('incorrect_selection:run-P', verify_bundle(changed)['errors'])

    def test_incorrect_aggregate_detected(self):
        changed = self.changed(); path = changed / 'report_metrics.json'; metrics = json.loads(path.read_text())
        metrics['cells'][0]['numerator'] += 100
        write(path, metrics); rehash(changed)
        self.assertIn('incorrect_aggregate_or_denominator', verify_bundle(changed)['errors'])

    def test_planned_attempted_accounting(self):
        changed = self.changed(); path = changed / 'execution_manifest.json'; manifest = json.loads(path.read_text())
        manifest['planned_runs'].append({'run_id': 'unattempted', 'condition': 'P'})
        write(path, manifest); generate_report(changed); rehash(changed)
        result = verify_bundle(changed)
        self.assertTrue(result['integrity_passed'], result)
        self.assertIn('planned_run_not_attempted:unattempted', result['blockers'])

    def test_attempt_missing_logs_is_integrity_error(self):
        changed = self.changed(); path = changed / 'execution_manifest.json'; manifest = json.loads(path.read_text())
        manifest['planned_runs'].append({'run_id': 'lost', 'condition': 'P'}); manifest['attempted_runs'].append('lost')
        write(path, manifest); generate_report(changed); rehash(changed)
        self.assertIn('attempt_missing_run_log:lost', verify_bundle(changed)['errors'])

    def test_budget_overrun_detected(self):
        changed = self.changed(); path = changed / 'runs/run-P/run.json'; run = json.loads(path.read_text()); run['budgets']['max_processes'] = 5
        write(path, run); generate_report(changed); rehash(changed)
        self.assertIn('budget_exceeded:run-P:subprocess_executions', verify_bundle(changed)['errors'])

    def test_freeze_order_violation_detected(self):
        changed = self.changed(); review = dict(self.review, frozen_at=T3)
        ledger(changed / 'reviews.jsonl', [review]); generate_report(changed); rehash(changed)
        self.assertTrue(any('candidate_execution_before_review_freeze:' in x for x in verify_bundle(changed)['errors']))

    def test_sanitized_hashes_and_environment_allowlist(self):
        write(self.root / 'provider.json', {'api_key': 'secret-value', 'env': {'LANG': 'C', 'MY_PRIVATE_VALUE': 'private'}})
        self.export()
        with zipfile.ZipFile(self.archive) as z:
            payload = json.loads(z.read('provider.json'))
            self.assertEqual(payload['api_key'], '[REDACTED]')
            self.assertNotIn('MY_PRIVATE_VALUE', payload['env'])
            hashes = json.loads(z.read('bundle_manifest.json'))['files']
            self.assertEqual(hashes['provider.json'], hashlib.sha256(z.read('provider.json')).hexdigest())
            self.assertNotIn(b'secret-value', z.read('provider.json'))

    def synthetic_policy(self):
        policy = {'schema_version': 1, 'synthetic_fixtures': [{
            'fixture_id': 'local-only', 'evidence': ['fixture.py:1'], 'reason': 'Synthetic loopback credential',
            'paths': ['fixture-evidence.json', 'fixture.log'], 'values': ['Basic dGVzdDp0ZXN0', 'synthetic-password']}]}
        write(self.root / 'export_policy.json', policy)

    def test_scoped_synthetic_auth_preserved_real_credentials_redacted(self):
        self.synthetic_policy()
        write(self.root / 'fixture-evidence.json', {'authorization': 'Basic dGVzdDp0ZXN0',
            'proxy_auth': 'Basic dGVzdDp0ZXN0', 'password': 'synthetic-password',
            'api_key': 'synthetic-password', 'other': {'authorization': 'Bearer actual-secret-value'},
            'absent': {'authorization': None}})
        write(self.root / 'unscoped.json', {'authorization': 'Basic dGVzdDp0ZXN0'})
        (self.root / 'fixture.log').write_text('Proxy-Authorization: Basic dGVzdDp0ZXN0\nAuthorization: Bearer actual-secret-value\n')
        self.export()
        with zipfile.ZipFile(self.archive) as z:
            row = json.loads(z.read('fixture-evidence.json'))
            self.assertEqual(row['authorization'], 'Basic dGVzdDp0ZXN0')
            self.assertEqual(row['proxy_auth'], 'Basic dGVzdDp0ZXN0')
            self.assertEqual(row['password'], 'synthetic-password')
            self.assertEqual(row['api_key'], '[REDACTED]')
            self.assertEqual(row['other']['authorization'], '[REDACTED]')
            self.assertIsNone(row['absent']['authorization'])
            self.assertEqual(json.loads(z.read('unscoped.json'))['authorization'], '[REDACTED]')
            self.assertIn(b'Proxy-Authorization: Basic dGVzdDp0ZXN0', z.read('fixture.log'))
            self.assertNotIn(b'actual-secret-value', z.read('fixture.log'))

    def test_unredacted_json_and_jsonl_bytes_are_unchanged(self):
        self.synthetic_policy()
        raw = b'{ "authorization" : "Basic dGVzdDp0ZXN0", "proxy_auth":null }\n\n'
        raw_lines = b'  {"id":"data-one", "note":"not a ledger"}\n\n{"id":"data-two"}'
        (self.root / 'fixture-evidence.json').write_bytes(raw)
        (self.root / 'arbitrary.jsonl').write_bytes(raw_lines)
        self.export()
        with zipfile.ZipFile(self.archive) as z:
            self.assertEqual(z.read('fixture-evidence.json'), raw)
            self.assertEqual(z.read('arbitrary.jsonl'), raw_lines)
            changed = {r['path'] for r in json.loads(z.read('redactions.json'))['transformations']}
            self.assertNotIn('fixture-evidence.json', changed)
            self.assertNotIn('arbitrary.jsonl', changed)

    def source_policy(self, relative):
        source = self.root / relative
        write(self.root / 'export_policy.json', {'schema_version': 2, 'synthetic_fixtures': [{
            'kind': 'python_test_source', 'fixture_id': 'export-redaction-regression-source',
            'evidence': [relative + ':test_scoped_synthetic_auth_preserved_real_credentials_redacted'],
            'reason': 'Literal dummy credentials are inputs and expected values in the redaction unit test, not credentials for a service.',
            'paths': [relative], 'sha256_by_path': {relative: hashlib.sha256(source.read_bytes()).hexdigest()},
            'values': ['Basic dGVzdDp0ZXN0', 'Bearer actual-secret-value']}]})

    def test_exported_source_redaction_regression_runs_in_clean_copy(self):
        # This reproduces the package-only failure: preserving fixture JSON is
        # insufficient when the exporter mutates the test's source literal.
        package = self.root / 'release_source'
        shutil.copytree(Path(__file__).resolve().parents[1] / 'repair_comparison', package / 'repair_comparison',
                        ignore=shutil.ignore_patterns('__pycache__'))
        (package / 'tests').mkdir()
        (package / 'tests/__init__.py').write_text('')
        relative = 'release_source/tests/test_comparison_bundle.py'
        shutil.copyfile(__file__, self.root / relative)
        self.source_policy(relative)
        write(self.root / 'unscoped-credential.json', {'authorization': 'Bearer actual-secret-value'})
        result = self.export()
        self.assertTrue(result['integrity_passed'], result)
        extracted = Path(self.temp.name) / 'clean-export'
        unpack(self.archive, extracted)
        self.assertEqual((extracted / relative).read_bytes(), Path(__file__).read_bytes())
        self.assertEqual(json.loads((extracted / 'unscoped-credential.json').read_text())['authorization'], '[REDACTED]')
        child = subprocess.run([sys.executable, '-m', 'unittest',
            'tests.test_comparison_bundle.BundleTests.test_scoped_synthetic_auth_preserved_real_credentials_redacted'],
            cwd=extracted / 'release_source', env={'PATH': os.environ.get('PATH', ''), 'PYTHONDONTWRITEBYTECODE': '1'},
            text=True, capture_output=True, timeout=30)
        self.assertEqual(child.returncode, 0, child.stdout + child.stderr)

    def test_source_fixture_policy_rejects_changed_file(self):
        relative = 'release_source/tests/test_fixture.py'
        path = self.root / relative; path.parent.mkdir(parents=True); path.write_text('x = 1\n')
        self.source_policy(relative)
        path.write_text('x = 2\n')
        with self.assertRaisesRegex(ValueError, 'hash mismatch'):
            self.export()

    def test_source_fixture_policy_rejects_wildcards(self):
        relative = 'release_source/tests/test_fixture.py'
        path = self.root / relative; path.parent.mkdir(parents=True); path.write_text('x = 1\n')
        self.source_policy(relative)
        policy = json.loads((self.root / 'export_policy.json').read_text())
        policy['synthetic_fixtures'][0]['paths'] = ['release_source/tests/*.py']
        policy['synthetic_fixtures'][0]['sha256_by_path'] = {'release_source/tests/*.py': '0' * 64}
        write(self.root / 'export_policy.json', policy)
        with self.assertRaisesRegex(ValueError, 'exact Python test paths'):
            self.export()

    def test_evidence_fixture_policy_cannot_exempt_python_source(self):
        relative = 'release_source/tests/test_fixture.py'
        path = self.root / relative; path.parent.mkdir(parents=True)
        path.write_text("header = 'Authorization: Bearer actual-secret-value'\n")
        write(self.root / 'export_policy.json', {'schema_version': 1, 'synthetic_fixtures': [{
            'fixture_id': 'evidence-only', 'evidence': ['fixture.log:1'], 'reason': 'Synthetic evidence header',
            'paths': ['release_source/*'], 'values': ['Bearer actual-secret-value']}]})
        self.export()
        with zipfile.ZipFile(self.archive) as archive:
            self.assertNotIn(b'actual-secret-value', archive.read(relative))

    def test_legacy_metric_tables_verify_without_rewriting_history(self):
        self.export()
        changed = Path(self.temp.name) / 'legacy'; unpack(self.archive, changed)
        generate_report(changed, schema_version=1); rehash(changed)
        result = verify_bundle(changed)
        self.assertTrue(result['integrity_passed'], result)
        self.assertTrue(any('Legacy metric schema v1' in warning for warning in result['warnings']))

    def test_redaction_hash_mapping_preserves_frozen_original_hash(self):
        original = b'{ "api_key" : "actual-secret-value" }\n'
        path = self.root / 'fixture-input.json'; path.write_bytes(original)
        expected = hashlib.sha256(original).hexdigest()
        write(self.root / 'sealed_evaluation_manifest.json', {'allowed_sources': [{'path': str(path), 'sha256': expected}]})
        result = self.export()
        self.assertTrue(result['integrity_passed'], result)
        self.assertIn('frozen_input_redacted:fixture-input.json', result['blockers'])
        with zipfile.ZipFile(self.archive) as z:
            mapping = next(r for r in json.loads(z.read('redactions.json'))['transformations'] if r['path'] == 'fixture-input.json')
            self.assertEqual(mapping['original_sha256'], expected)
            self.assertEqual(mapping['exported_sha256'], hashlib.sha256(z.read('fixture-input.json')).hexdigest())
            self.assertEqual(json.loads(z.read('sealed_evaluation_manifest.json'))['allowed_sources'][0]['sha256'], expected)

    def test_external_map_verifies_original_frozen_file_and_selection(self):
        payload = b'{  "property": "public contract" }\n'
        target = self.root / 'inputs' / 'public.json'; target.parent.mkdir(); target.write_bytes(payload)
        expected = hashlib.sha256(payload).hexdigest()
        write(self.root / 'external_path_map.json', {'/unavailable/original/public.json': 'inputs/public.json'})
        write(self.root / 'sealed_evaluation_manifest.json', {'allowed_sources': [{'path': '/unavailable/original/public.json', 'sha256': expected}]})
        selection_path = self.root / 'runs' / 'run-P' / 'selection.json'; write(selection_path, self.selection)
        write(self.root / 'evaluation_closure.json', {'runs': [{'selection_path': str(selection_path), 'selection_sha256': hashlib.sha256(selection_path.read_bytes()).hexdigest()}]})
        result = self.export()
        self.assertTrue(result['integrity_passed'], result)
        self.assertEqual([r['status'] for r in result['frozen_input_link_checks']], ['verified', 'verified'])

    def test_unmapped_absolute_frozen_input_is_explicit_blocker(self):
        write(self.root / 'sealed_evaluation_manifest.json', {'fixture_files': [{'path': '/unavailable/private/fixture.py', 'sha256': '0'*64}]})
        result = self.export()
        self.assertTrue(result['integrity_passed'], result)
        self.assertTrue(any(x.startswith('unresolved_frozen_input:') for x in result['blockers']))
        self.assertEqual(result['frozen_input_link_checks'][0]['status'], 'unmapped')

    def test_changed_frozen_input_is_an_integrity_error(self):
        (self.root / 'fixture-input.json').write_text('{"property":"changed"}')
        write(self.root / 'sealed_evaluation_manifest.json', {'fixture_files': [{'path': str(self.root / 'fixture-input.json'), 'sha256': '0'*64}]})
        result = self.export()
        self.assertFalse(result['integrity_passed'])
        self.assertTrue(any(x.startswith('frozen_input_hash_mismatch:') for x in result['errors']))

    def test_hidden_tree_never_exported(self):
        (self.root / 'evaluator_only').mkdir(); (self.root / 'evaluator_only/private.txt').write_text('reserved')
        self.export()
        with zipfile.ZipFile(self.archive) as z: self.assertFalse(any('evaluator_only' in n for n in z.namelist()))

    def test_existing_empty_artifact_directories_survive_with_honest_index(self):
        for name in ('generated_tests', 'prompts_and_model_settings', 'audit_packets'):
            (self.root / name).mkdir()
        result = self.export()
        self.assertFalse(any(blocker.startswith('missing_directory:') for blocker in result['blockers']))
        with zipfile.ZipFile(self.archive) as archive:
            self.assertIn(b'No files of this artifact type were recorded.', archive.read('generated_tests/ARTIFACT_INDEX.txt'))

    def test_zip_path_traversal_rejected(self):
        with zipfile.ZipFile(self.archive, 'w') as z: z.writestr('../escaped.txt', 'bad')
        self.assertEqual(verify_bundle(self.archive)['exit_status'], 1)

    def test_no_bundle_overwrite(self):
        self.export()
        with self.assertRaises(FileExistsError): self.export()

    def test_every_table_cell_has_record_denominators(self):
        metrics = compute_metrics(load_records(self.root))
        for cell in metrics['cells']:
            self.assertEqual(cell['numerator'], len(cell['numerator_ids']))
            self.assertEqual(cell['denominator'], len(cell['denominator_ids']))
            self.assertIn('exclusion_ids', cell)

    def test_metric_record_ids_have_exported_locations(self):
        metrics = compute_metrics(load_records(self.root))
        for cell in metrics['cells']:
            for identity in cell['numerator_ids'] + cell['denominator_ids'] + cell['exclusion_ids']:
                self.assertIn(identity, metrics['record_locations'], cell)

    def test_invalid_run_has_only_administrative_fallback(self):
        result = derive_selection(['a', 'b'], [], [], [], condition='P', run_status='invalid')
        self.assertEqual(result['status'], 'inconclusive')
        self.assertIsNone(result['recommendation'])
        self.assertEqual(result['administrative_fallback'], 'a')

    def test_cumulative_usage_not_double_counted(self):
        ledger(self.root / 'usage.jsonl', [record('u1', timestamp=T1, cumulative={'calls': 1, 'input_tokens': 10, 'output_tokens': 5}),
                                         record('u2', timestamp=T2, cumulative={'calls': 2, 'input_tokens': 25, 'output_tokens': 9})])
        cells = compute_metrics(load_records(self.root))['cells']
        value = next(c['value'] for c in cells if c['condition'] == 'P' and c['metric'] == 'input_tokens')
        self.assertEqual(value, 25)

    def nested_executions(self):
        rows = [dict(row, process_count=5,
                     execution_support={'process_count': 4, 'processes': [{}, {}, {}, {}]}) for row in self.rows]
        ledger(self.root / 'raw_runs.jsonl', rows)
        write(self.root / 'runs/run-P/run.json', dict(self.run, processes=30))
        return rows

    def test_nested_launch_receipts_reconcile_with_run_total(self):
        self.nested_executions()
        result = self.export()
        self.assertTrue(result['integrity_passed'], result)
        cells = compute_metrics(load_records(self.root))['cells']
        values = {row['metric']: row['value'] for row in cells if row['condition'] == 'P'}
        self.assertEqual(values['worker_executions'], 6)
        self.assertEqual(values['controlled_process_launches'], 30)

    def test_nested_launches_cannot_bypass_process_budget(self):
        self.nested_executions()
        run = json.loads((self.root / 'runs/run-P/run.json').read_text())
        run['budgets']['max_processes'] = 20
        write(self.root / 'runs/run-P/run.json', run)
        self.assertIn('budget_exceeded:run-P:subprocess_executions', self.export()['errors'])

    def test_nested_receipt_mismatch_detected(self):
        rows = self.nested_executions()
        rows[0]['execution_support']['processes'] = []
        ledger(self.root / 'raw_runs.jsonl', rows)
        self.assertTrue(any(error.startswith('helper_process_receipt_mismatch:') for error in self.export()['errors']))

    def test_worker_count_cannot_substitute_for_nested_run_total(self):
        self.nested_executions()
        write(self.root / 'runs/run-P/run.json', self.run)
        self.assertIn('missing_execution_records:run-P', self.export()['errors'])


if __name__ == '__main__': unittest.main()
