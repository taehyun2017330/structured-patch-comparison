"""Shared helper documentation boundaries and pre-provider launch accounting."""
import copy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from repair_comparison.engine import generate
from repair_comparison.preparation import _public_support_sources, prepare
from repair_comparison.runner import generate_stage
from repair_pipeline.common import tree_files, write_json
from tests.test_comparison_engine import FakeProvider, case, protocol


class SupportIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.docs = Path(__file__).resolve().parents[1] / 'repair_comparison/support/README.txt'
        self.document = {'source_id': 'shared-c-execution-helper-v1', 'path': str(self.docs),
                         'sha256': hashlib.sha256(self.docs.read_bytes()).hexdigest()}

    def support_case(self, document=None):
        return {'issue_id': 'support-fixture', 'context_files': ['original.py'],
                'context_snippets': [{'path': 'original.py', 'start_line': 1, 'end_line': 1}],
                'public_support_documents': [document or self.document]}

    def test_exact_shared_document_snapshot_has_public_path_and_preserved_bytes(self):
        sources = _public_support_sources(self.support_case())
        self.assertEqual(sources, [{'source_id': self.document['source_id'],
                                  'path': 'execution_helpers/README.txt', 'content': self.docs.read_text()}])
        self.assertNotIn(str(self.docs.parent), json.dumps(sources))

    def test_changed_document_hash_fails_before_source_copy_or_eligibility(self):
        inputs = self.support_case(dict(self.document, sha256='0' * 64))
        with patch('repair_comparison.preparation.validate_source_manifest') as source_validation, \
                patch('repair_comparison.preparation.subprocess.run') as process:
            with self.assertRaisesRegex(ValueError, 'changed after freeze'):
                prepare(inputs, self.root / 'attempt', seed=1)
            source_validation.assert_not_called()
            process.assert_not_called()
        record = json.loads((self.root / 'attempt/preparation_status.json').read_text())
        self.assertEqual(record['status'], 'incomplete')

    def test_external_document_is_rejected_before_hash_or_content_read(self):
        hidden = self.root / 'hidden.txt'
        hidden.write_text('synthetic nonpublic fixture')
        with patch('repair_comparison.preparation.sha') as hasher:
            with self.assertRaisesRegex(ValueError, 'outside the bundled support'):
                _public_support_sources(self.support_case(dict(self.document, path=str(hidden))))
            hasher.assert_not_called()

    def test_symlink_to_allowed_document_is_still_rejected(self):
        alias = self.root / 'alias.txt'
        alias.symlink_to(self.docs)
        with self.assertRaisesRegex(ValueError, 'outside the bundled support'):
            _public_support_sources(self.support_case(dict(self.document, path=str(alias))))

    def test_reserved_issue_context_and_snippet_ids_are_rejected(self):
        for source_id in ('issue', 'context00', 'snippet00'):
            with self.subTest(source_id=source_id), self.assertRaisesRegex(ValueError, 'Duplicate or reserved'):
                _public_support_sources(self.support_case(dict(self.document, source_id=source_id)))

    def test_repeated_support_source_id_is_rejected(self):
        inputs = self.support_case()
        inputs['public_support_documents'].append(copy.deepcopy(self.document))
        with self.assertRaisesRegex(ValueError, 'Duplicate or reserved'):
            _public_support_sources(inputs)

    def test_all_live_roles_get_identical_shared_documentation_without_candidate_review_leak(self):
        inputs = case()
        inputs['public_context']['sources'].extend(_public_support_sources(self.support_case()))
        document_snapshots = []
        for condition in ('B1', 'B2', 'P'):
            provider = FakeProvider(condition=condition)
            def executor(*args):
                return {'status': 'pass', 'valid': True, 'reach_verified': True,
                        'observation_verified': True, 'supported_expectation': True, 'process_count': 1}
            result = generate(inputs, protocol(max_tests=1, max_properties=1, max_rounds=1),
                              condition, 1, provider, executor, self.root / condition)
            self.assertEqual(result['status'], 'complete', result)
            self.assertTrue(any(call['phase'] == 'review' for call in provider.calls))
            for call in provider.calls:
                visible = call['payload']['input']
                document = next(s for s in visible['public_context']['sources']
                                if s['source_id'] == self.document['source_id'])
                document_snapshots.append(document)
                if call['phase'] == 'review' or condition == 'B1':
                    self.assertNotIn('candidate secret patch', json.dumps(visible))
                    self.assertNotIn('hidden-system-', json.dumps(visible))
        self.assertGreaterEqual(len(document_snapshots), 8)
        self.assertTrue(all(document == document_snapshots[0] for document in document_snapshots))

    def launch_inputs(self, ceiling):
        inputs = case()
        checkout = self.root / 'checkout'
        checkout.mkdir()
        inputs.update(eligible=True, python=sys.executable, execution_support={'frozen': 'test-fixture'},
                      checkouts={'original': str(checkout)}, source_snapshots={'original': tree_files(checkout)})
        budgets = protocol(max_tests=1, max_properties=1, max_processes_per_scenario=ceiling)
        for name, value in [('case', inputs), ('protocol', budgets), ('provider', {}),
                            ('boundary', {'verified': True}),
                            ('evaluation', {'frozen_at': '2000-01-01T00:00:00+00:00',
                                            'cases': [{'issue_id': inputs['issue_id']}]})]:
            write_json(self.root / (name + '.json'), value)

    def invoke_stage(self):
        return generate_stage(self.root / 'case.json', self.root / 'protocol.json', self.root / 'provider.json',
                              self.root / 'generation', condition='B1', repetition=1,
                              boundary_path=self.root / 'boundary.json',
                              evaluation_manifest=self.root / 'evaluation.json')

    def test_native_helper_launch_unit_mismatch_stops_before_provider(self):
        self.launch_inputs(1)
        with patch('repair_comparison.runner.CodexProvider') as provider:
            with self.assertRaisesRegex(ValueError, 'five controlled launch slots'):
                self.invoke_stage()
            provider.assert_not_called()

    def test_matching_launch_unit_passes_exact_manifest_to_executor(self):
        self.launch_inputs(5)
        with patch('repair_comparison.runner.CodexProvider') as provider, \
                patch('repair_comparison.runner.ScenarioExecutor') as executor, \
                patch('repair_comparison.runner.generate', return_value={'status': 'fixture'}) as generation:
            self.assertEqual(self.invoke_stage(), {'status': 'fixture'})
            provider.assert_called_once()
            self.assertEqual(executor.call_args.kwargs['support_manifest'], {'frozen': 'test-fixture'})
            self.assertEqual(executor.call_args.kwargs['max_processes'], 60)
            generation.assert_called_once()


if __name__ == '__main__':
    unittest.main()
