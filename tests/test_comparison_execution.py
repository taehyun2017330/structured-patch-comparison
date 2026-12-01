"""Regression checks for trace attribution, per-version mapping and exception safety."""
from pathlib import Path
import sys
import tempfile
import unittest

from repair_comparison.execution import ScenarioExecutor


class ComparisonExecutionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.checkouts = {}
        for version in ('original', 'candidate'):
            path = self.root / version
            path.mkdir()
            self.checkouts[version] = path
        self.executor = ScenarioExecutor(self.checkouts, sys.executable, self.root / 'executions',
                                         engineering_native=True)

    def write(self, original, candidate=None):
        for version, path in self.checkouts.items():
            (path / 'operation.py').write_text(original if version == 'original' or candidate is None else candidate)

    def scenario(self, source=None, *, lines=(2,), requires_success=True, expected=7):
        return {'version_id': 'test-v1', 'test_id': 'supported-read',
                'source': source or 'from operation import read\ndef test_scenario(observe):\n    observe("result", read())\n',
                'trace_targets': [{'target_id': 'read', 'path': 'operation.py', 'symbol': 'read', 'lines': list(lines)}],
                'properties': [{'property_id': 'result', 'expected': expected,
                                'target_ids': ['read'], 'requires_success': requires_success}]}

    def execute(self, test=None, version='candidate'):
        return self.executor(test or self.scenario(), version, 1, 'final')

    def test_wrong_value_and_target_name_error_are_evidence_bound_failures(self):
        self.write('def read():\n    return 7\n', 'def read():\n    return 2\n')
        wrong = self.execute()
        self.assertEqual(wrong['status'], 'fail', wrong)
        self.write('def read():\n    return 7\n', 'def read():\n    return missing_name\n')
        error = self.execute()
        self.assertEqual(error['status'], 'fail', error)
        self.assertEqual(error['kind'], 'required_success_violation')
        self.assertTrue(error['reach_verified'])
        self.assertTrue(error['observation_verified'])
        self.assertEqual(error['exception_attribution']['required_success_properties'], ['result'])
        self.assertEqual(error['operation_targets_reached'], ['read'])
        self.assertEqual(error['function_targets_reached'], ['read'])

    def test_success_not_required_keeps_target_exception_unknown(self):
        self.write('def read():\n    return 7\n', 'def read():\n    return missing_name\n')
        result = self.execute(self.scenario(requires_success=False))
        self.assertEqual(result['status'], 'unknown')
        self.assertFalse(result['valid'])

    def test_fixture_name_error_before_and_after_target_remains_unknown(self):
        self.write('def read():\n    return 7\n')
        for call in ('', '    read()\n'):
            test = self.scenario('from operation import read\ndef test_scenario(observe):\n' + call +
                                 '    observe("result", missing_fixture)\n')
            result = self.execute(test)
            self.assertEqual(result['status'], 'unknown', result)
            self.assertEqual(result['kind'], 'fixture_or_harness_exception')
            self.assertEqual(result['exception_attribution']['target_ids'], [])

    def test_fixture_callback_is_not_candidate_failure(self):
        self.write('def read(callback):\n    return callback()\n')
        source = ('from operation import read\ndef callback():\n    return fixture_missing\n'
                  'def test_scenario(observe):\n    observe("result", read(callback))\n')
        result = self.execute(self.scenario(source))
        self.assertEqual(result['status'], 'unknown', result)
        self.assertEqual(result['kind'], 'fixture_or_harness_exception')
        self.assertEqual(result['exception_attribution']['target_ids'], [])

    def test_fixture_callback_inside_checkout_is_still_unknown(self):
        self.write('def read(callback):\n    return callback()\n')
        for checkout in self.checkouts.values():
            (checkout / 'fixture_helper.py').write_text('def callback():\n    return missing_fixture_value\n')
        source = ('from operation import read\nfrom fixture_helper import callback\n'
                  'def test_scenario(observe):\n    observe("result", read(callback))\n')
        result = self.execute(self.scenario(source))
        self.assertEqual(result['status'], 'unknown', result)
        self.assertEqual(result['exception_attribution']['target_ids'], [])

    def test_import_side_effect_is_not_mistaken_for_scenario_operation(self):
        self.write('def read():\n    return 7\n',
                   'def read():\n    return missing_name\nread()\n')
        result = self.execute()
        self.assertEqual(result['status'], 'unknown', result)
        self.assertEqual(result['kind'], 'scenario_import_or_setup_exception')
        self.assertEqual(result['function_targets_reached'], [])
        self.assertEqual(result['exception_attribution']['phase'], 'scenario_import')

    def test_import_inside_scenario_does_not_authorize_module_side_effect(self):
        self.write('def read():\n    return 7\n',
                   'def read():\n    return missing_name\nread()\n')
        source = 'def test_scenario(observe):\n    from operation import read\n    observe("result", read())\n'
        result = self.execute(self.scenario(source))
        self.assertEqual(result['status'], 'unknown', result)
        self.assertEqual(result['kind'], 'scenario_import_or_setup_exception')
        self.assertEqual(result['function_targets_reached'], [])
        self.assertEqual(result['setup_target_ids'], ['read'])
        self.assertTrue(result['exception_attribution']['import_or_module_initialization'])

    def test_environment_and_dependency_errors_stay_unknown_after_entry(self):
        for statement in ('raise FileNotFoundError("fixture absent")',
                          'raise ConnectionError("fixture unavailable")',
                          'raise ImportError("dependency absent")',
                          'raise RuntimeError("unclassified runtime condition")'):
            self.write('def read():\n    return 7\n', 'def read():\n    ' + statement + '\n')
            result = self.execute()
            self.assertEqual(result['status'], 'unknown', result)
            self.assertFalse(result['valid'])
            self.assertEqual(result['function_targets_reached'], ['read'])

    def test_comment_shift_maps_original_operation_and_preserves_pass(self):
        self.write('def read():\n    return 7\n', '# module comment\ndef read():\n    # operation comment\n    return 7\n')
        result = self.execute()
        self.assertEqual(result['status'], 'pass', result)
        self.assertEqual(result['target_mappings'][0]['original_lines'], [2])
        self.assertEqual(result['target_mappings'][0]['resolved_lines'], [4])
        self.assertEqual(result['operation_targets_reached'], ['read'])
        self.assertEqual(result['function_call_counts']['read'], 1)
        self.assertNotEqual(result['target_mappings'][0]['original_source_sha256'],
                            result['target_mappings'][0]['source_sha256'])

    def test_mixed_header_and_operation_lines_survive_comment_shift(self):
        self.write('def read():\n    return 7\n',
                   '# module comment\ndef read():\n    # operation comment\n    return 7\n')
        result = self.execute(self.scenario(lines=(1, 2)))
        self.assertEqual(result['status'], 'pass', result)
        mapping = result['target_mappings'][0]
        self.assertEqual(mapping['original_function_entry_lines'], [1])
        self.assertEqual(mapping['original_operation_lines'], [2])
        self.assertEqual(mapping['resolved_function_header_lines'], [2])
        self.assertEqual(mapping['resolved_lines'], [4])
        self.assertEqual(result['function_targets_reached'], ['read'])
        self.assertEqual(result['operation_targets_reached'], ['read'])

    def test_header_only_reference_claims_function_entry_not_operation(self):
        self.write('def read():\n    return 7\n', '# shifted\ndef read():\n    return 7\n')
        result = self.execute(self.scenario(lines=(1,)))
        self.assertEqual(result['status'], 'pass', result)
        self.assertEqual(result['target_mappings'][0]['mapping_status'], 'function_only')
        self.assertEqual(result['target_mappings'][0]['original_function_entry_lines'], [1])
        self.assertEqual(result['target_mappings'][0]['resolved_lines'], [])
        self.assertEqual(result['function_targets_reached'], ['read'])
        self.assertEqual(result['operation_targets_reached'], [])

    def test_decorator_header_is_an_explicit_function_entry_reference(self):
        source = 'def decorator(function):\n    return function\n@decorator\ndef read():\n    return 7\n'
        self.write(source, '# shifted\n' + source)
        result = self.execute(self.scenario(lines=(3, 4)))
        self.assertEqual(result['status'], 'pass', result)
        self.assertEqual(result['target_mappings'][0]['mapping_status'], 'function_only')
        self.assertEqual(result['target_mappings'][0]['original_function_entry_lines'], [3, 4])
        self.assertEqual(result['operation_targets_reached'], [])

    def test_comment_and_blank_lines_are_not_misclassified_as_headers(self):
        self.write('def read(\n    # declaration comment\n\n):\n    return 7\n')
        for invalid in (2, 3, 6):
            result = self.execute(self.scenario(lines=(1, invalid, 5)))
            self.assertEqual(result['status'], 'unknown', result)
            self.assertEqual(result['target_mappings'][0]['mapping_status'], 'unresolved')

    def test_changed_operation_after_insertion_is_mapped(self):
        self.write('def read():\n    return 7\n', 'def read():\n    unrelated = 1\n    return missing_name\n')
        result = self.execute()
        self.assertEqual(result['status'], 'fail', result)
        self.assertEqual(result['target_mappings'][0]['resolved_lines'], [3])

    def test_semantically_identical_statement_relocation_maps_by_ast(self):
        self.write('def read():\n    value = 7\n    irrelevant = 2\n    return value\n',
                   'def read():\n    irrelevant = 2\n    value = 7\n    return value\n')
        result = self.execute()
        self.assertEqual(result['status'], 'pass', result)
        self.assertEqual(result['target_mappings'][0]['resolved_lines'], [3])

    def test_unreached_operation_is_unknown_despite_function_entry(self):
        source = 'def read():\n    if False:\n        return 9\n    return 7\n'
        self.write(source, '# moved\n' + source)
        result = self.execute(self.scenario(lines=(3,)))
        self.assertEqual(result['status'], 'unknown', result)
        self.assertEqual(result['function_targets_reached'], ['read'])
        self.assertEqual(result['operation_targets_reached'], [])
        self.assertFalse(result['reach_verified'])
        self.assertEqual(result['target_mappings'][0]['resolved_lines'], [4])

    def test_unrelated_exception_does_not_bind_to_prior_operation(self):
        source = 'def read():\n    value = 7\n    return value\n'
        self.write(source, 'def read():\n    value = 7\n    return missing_name\n')
        result = self.execute(self.scenario(lines=(2,)))
        self.assertEqual(result['status'], 'unknown', result)
        self.assertEqual(result['operation_targets_reached'], ['read'])
        self.assertEqual(result['exception_attribution']['target_ids'], [])

    def test_untraced_project_helper_exception_remains_unknown(self):
        source = 'def helper():\n    return 7\ndef read():\n    return helper()\n'
        candidate = 'def helper():\n    return missing_name\ndef read():\n    return helper()\n'
        self.write(source, candidate)
        result = self.execute(self.scenario(lines=(4,)))
        self.assertEqual(result['status'], 'unknown', result)
        self.assertEqual(result['exception_attribution']['target_ids'], [])

    def test_explicitly_declared_helper_can_bind_its_own_exception(self):
        source = 'def helper():\n    return 7\ndef read():\n    return helper()\n'
        candidate = 'def helper():\n    return missing_name\ndef read():\n    return helper()\n'
        self.write(source, candidate)
        test = self.scenario(lines=(4,))
        test['trace_targets'].append({'target_id': 'helper', 'path': 'operation.py',
                                      'symbol': 'helper', 'lines': [2]})
        test['properties'][0]['target_ids'].append('helper')
        result = self.execute(test)
        self.assertEqual(result['status'], 'fail', result)
        self.assertEqual(result['exception_attribution']['target_ids'], ['helper'])

    def test_equal_return_in_different_branch_cannot_steal_operation_mapping(self):
        self.write('def read(flag):\n    if flag:\n        return 7\n    return 8\n',
                   'def read(flag):\n    if flag:\n        return 9\n    return 7\n')
        source = 'from operation import read\ndef test_scenario(observe):\n    observe("result", read(True))\n'
        result = self.execute(self.scenario(source, lines=(3,)))
        self.assertEqual(result['status'], 'fail', result)
        self.assertEqual(result['target_mappings'][0]['resolved_lines'], [3])
        self.assertEqual(result['target_mappings'][0]['statement_mappings'][0]['method'],
                         'anchored_block_replacement')

    def test_ambiguous_replacement_never_uses_stale_numeric_line(self):
        self.write('def read():\n    return 7\n', 'def read():\n    if True:\n        return 7\n    return 8\n')
        # The same literal in a newly introduced control-flow role cannot stand
        # in for the existing function-body operation.
        result = self.execute()
        self.assertEqual(result['status'], 'unknown', result)
        self.assertEqual(result['target_mappings'][0]['resolved_lines'], [4])
        self.write('def read():\n    return 7\n', 'def read():\n    if True:\n        return 8\n    else:\n        return 9\n')
        result = self.execute()
        self.assertEqual(result['status'], 'unknown', result)
        self.assertEqual(result['target_mappings'][0]['mapping_status'], 'unresolved')

    def test_wrong_symbol_and_nonexecutable_original_line_remain_unknown(self):
        self.write('def read():\n    # no operation\n    return 7\n')
        result = self.execute(self.scenario(lines=(2,)))
        self.assertEqual(result['status'], 'unknown', result)
        self.assertEqual(result['target_mappings'][0]['mapping_status'], 'unresolved')
        test = self.scenario(lines=())
        test['trace_targets'][0]['symbol'] = 'missing'
        result = self.execute(test)
        self.assertEqual(result['status'], 'unknown', result)
        self.assertEqual(result['function_targets_reached'], [])

    def test_empty_lines_record_function_only_without_claiming_operation_reach(self):
        self.write('def read():\n    return 7\n')
        result = self.execute(self.scenario(lines=()))
        self.assertEqual(result['status'], 'pass', result)
        self.assertEqual(result['function_targets_reached'], ['read'])
        self.assertEqual(result['operation_targets_reached'], [])
        self.assertEqual(result['target_mappings'][0]['mapping_status'], 'function_only')

    def test_required_success_observation_can_reject_through_existing_selection(self):
        from repair_comparison.selection import derive_selection
        self.write('def read():\n    return 7\n', 'def read():\n    return missing_name\n')
        test = self.scenario()
        test['test_version_id'] = 'test-v1'
        test['test_sha256'] = __import__('hashlib').sha256(test['source'].encode()).hexdigest()
        rows = [self.executor(test, version, repeat, 'final')
                for version in ('candidate', 'original') for repeat in (1, 2)]
        review = {'test_version_id': 'test-v1', 'test_sha256': test['test_sha256'], 'verdict': 'admit',
                  'id': 'review-1', 'frozen_at': '2000-01-01T00:00:00+00:00'}
        selected = derive_selection(['candidate', 'original'], [test], [review], rows,
                                    run_id='regression', condition='P')
        self.assertEqual(selected['matrix'][0]['outcomes']['candidate'], 'fail', selected)
        self.assertEqual(selected['status'], 'unique_survivor', selected)
        self.assertEqual(selected['selected_candidate'], 'original', selected)


if __name__ == '__main__':
    unittest.main()
