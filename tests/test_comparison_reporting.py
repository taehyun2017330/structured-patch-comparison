"""Outcome accounting regressions; synthetic records are not method evidence."""
import copy
import json
from pathlib import Path
import tempfile
import unittest

from repair_comparison.reporting import compute_metrics, load_records
from repair_comparison.selection import derive_selection
from tests.test_comparison_bundle import fixture, ledger, record, write, T3


class ReportingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.test, self.review, self.executions, self.run, self.selection = fixture(self.root)
        ledger(self.root / 'independent_evaluation.jsonl', [
            record('eval-' + candidate, candidate_id=candidate, complete=True, status=status,
                   components={key: {'status': status} for key in ('E1', 'E2', 'E3')})
            for candidate, status in (('a', 'failure'), ('b', 'success'))])

    def tearDown(self):
        self.temp.cleanup()

    def metrics(self):
        return compute_metrics(load_records(self.root))

    def cell(self, metric, condition='P'):
        return next(cell for cell in self.metrics()['cells'] if cell['metric'] == metric and cell['condition'] == condition)

    def test_invalid_recommendation_never_credits_method_or_proxy(self):
        write(self.root / 'runs/run-P/run.json', dict(self.run, status='invalid'))
        invalid = derive_selection(['a', 'b'], [self.test], [self.review], self.executions,
                                   run_id='run-P', condition='P', run_status='invalid')
        # Change frozen order to the known successful candidate; fallback success
        # must remain separate even when the invalid run retains stable evidence.
        invalid['administrative_fallback'] = 'b'
        ledger(self.root / 'selections.jsonl', [record('selection', **invalid)])
        self.assertEqual(self.cell('completed_recommendation_success')['value'], 0)
        self.assertEqual(self.cell('test_supported_selection_success')['value'], 0)
        self.assertEqual(self.cell('useful_rejection_proxy')['value'], 0)
        self.assertEqual(self.cell('invalid_run_administrative_fallback_outcome_success')['value'], 1)
        row = self.metrics()['issue_averages'][0]
        self.assertEqual(row['completed_recommendation_success'], 0)
        self.assertEqual(row['useful_rejection_proxy'], 0)
        self.assertEqual(row['denominator_ids'], ['run-P'])

    def test_missing_planned_attempt_remains_in_success_denominator(self):
        manifest = json.loads((self.root / 'execution_manifest.json').read_text())
        manifest['planned_runs'].append(dict(manifest['planned_runs'][0], run_id='missing-P', repetition=2))
        manifest['attempted_runs'].append('missing-P')
        write(self.root / 'execution_manifest.json', manifest)
        cell = self.cell('completed_recommendation_success')
        self.assertEqual(cell['value'], .5)
        self.assertEqual(cell['numerator_ids'], ['run-P'])
        self.assertEqual(cell['denominator_ids'], ['run-P', 'missing-P'])
        self.assertEqual(self.cell('missing_run_records')['numerator_ids'], ['missing-P'])
        row = self.metrics()['issue_averages'][0]
        self.assertEqual(row['completed_recommendation_success'], .5)
        self.assertEqual(row['test_supported_selection_success'], .5)

    def test_completed_ordinary_fallback_and_test_supported_selection_are_separate(self):
        empty = record('selection', **derive_selection(['a', 'b'], [], [], [], run_id='run-P', condition='P'))
        ledger(self.root / 'selections.jsonl', [empty])
        self.assertEqual(self.cell('completed_recommendations')['value'], 1)
        self.assertEqual(self.cell('ordinary_fallbacks')['value'], 1)
        self.assertEqual(self.cell('test_supported_selections')['value'], 0)
        self.assertEqual(self.cell('ordinary_fallback_outcome_success')['value'], 0)
        self.assertIsNone(self.cell('administrative_fallback_outcome_success')['value'])

    def test_unique_survivor_is_reported_as_test_supported(self):
        self.assertEqual(self.cell('completed_recommendation_success')['value'], 1)
        self.assertEqual(self.cell('test_supported_selection_success')['value'], 1)
        self.assertEqual(self.cell('ordinary_fallbacks')['value'], 0)
        self.assertEqual(self.cell('administrative_fallbacks')['value'], 0)

    def test_unknown_original_prevents_proxy_rejection(self):
        changed = copy.deepcopy(self.selection)
        changed['matrix'][0]['original']['status'] = 'unknown'
        ledger(self.root / 'selections.jsonl', [changed])
        self.assertEqual(self.cell('useful_rejection_proxy')['value'], 0)
        self.assertEqual(self.cell('test_supported_selection_success')['value'], 0)
        self.assertEqual(self.metrics()['issue_averages'][0]['useful_rejection_proxy'], 0)

    def test_incomplete_pool_exclusion_is_explicit(self):
        ledger(self.root / 'independent_evaluation.jsonl', [])
        cell = self.cell('completed_recommendation_success')
        self.assertIsNone(cell['value'])
        self.assertEqual(cell['exclusion_ids'], ['run-P'])
        self.assertIsNone(self.metrics()['issue_averages'][0]['completed_recommendation_success'])

    def test_paired_comparison_counts_invalid_attempt_as_failure_not_fallback_success(self):
        baseline = dict(self.run, id='run-B0', run_id='run-B0', condition='B0', final_tests=[])
        write(self.root / 'runs/run-B0/run.json', baseline)
        base_selection = record('selection-B0', **derive_selection(['b', 'a'], [], [], [], run_id='run-B0', condition='B0'))
        invalid = record('selection', **derive_selection(['b', 'a'], [], [], [], run_id='run-P', condition='P', run_status='invalid'))
        write(self.root / 'runs/run-P/run.json', dict(self.run, status='invalid'))
        ledger(self.root / 'selections.jsonl', [base_selection, invalid])
        pairs = self.metrics()['paired_issue_comparisons']
        comparison = next(row for row in pairs if row['comparison'] == 'P-minus-B0' and row['metric'] == 'completed_recommendation_success')
        self.assertEqual(comparison['mean_difference'], -1)
        self.assertIsNone(comparison['exploratory_paired_bootstrap_95_interval'])
        self.assertEqual(comparison['raw_run_ids']['synthetic']['P'], ['run-P'])
        self.assertEqual(self.cell('unresolved_vs_B0')['value'], 1)
        self.assertEqual(self.cell('unchanged_vs_B0')['value'], 0)

    def test_v1_is_explicit_compatibility_only(self):
        write(self.root / 'runs/run-P/run.json', dict(self.run, status='invalid'))
        invalid = record('selection', **derive_selection(['b', 'a'], [], [], [], run_id='run-P', condition='P', run_status='invalid'))
        ledger(self.root / 'selections.jsonl', [invalid])
        records = load_records(self.root)
        self.assertEqual(compute_metrics(records, schema_version=1)['issue_averages'][0]['selection_success'], 1)
        self.assertEqual(compute_metrics(records)['issue_averages'][0]['completed_recommendation_success'], 0)
        self.assertEqual(compute_metrics(records)['schema_version'], 2)


if __name__ == '__main__':
    unittest.main()
