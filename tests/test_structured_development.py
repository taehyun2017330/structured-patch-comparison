"""Synthetic checks of evidence, revision, and selection decisions."""
import unittest

from scripts.run_structured_development import assess_evidence, revision_action, select, stable_result


class StructuredDecisions(unittest.TestCase):
    def result(self, outcomes, action='stop_completed'):
        return {'admission': 'admitted', 'next_action': action, 'outcomes': outcomes}

    def test_unique_survivor_does_not_imply_changed_baseline(self):
        out = select(['A', 'B'], {'U': self.result({'A': 'pass', 'B': 'fail'})})
        self.assertEqual(out['state'], 'unique_survivor')
        self.assertFalse(out['changed_recommendation'])
        self.assertFalse(out['independent_correctness_evaluated_here'])

    def test_tie_empty_and_no_test_are_distinct(self):
        self.assertEqual(select(['A', 'B'], {})['fallback_reason'], 'no_valid_tests')
        self.assertEqual(select(['A', 'B'], {'U': self.result({'A': 'pass', 'B': 'pass'})})['state'], 'tie')
        out = select(['A', 'B'], {'U': self.result({'A': 'fail', 'B': 'fail'})})
        self.assertEqual(out['state'], 'no_survivors')
        self.assertTrue(out['fallback'])

    def test_unknown_never_eliminates_competitor(self):
        out = select(['A', 'B'], {'U': self.result({'A': 'pass', 'B': 'unknown'}, 'revise_once')})
        self.assertEqual(out['state'], 'inconclusive')
        self.assertIsNone(out['selected'])

    def test_stability_checks_observations_and_repeats(self):
        one = {'status': 'pass', 'observations': [{'label': 'x', 'value': 1}], 'line_sets': {}, 'call_counts': {}}
        two = {**one, 'observations': [{'label': 'x', 'value': 2}]}
        self.assertEqual(stable_result([one, one]), 'pass')
        self.assertEqual(stable_result([one, two]), 'unknown')
        self.assertEqual(stable_result([one]), 'unknown')

    def test_revision_bound_and_failure_stop(self):
        good = [{'reach': True, 'observation': True}]
        self.assertEqual(revision_action(True, ['pass', 'fail'], good, 0), 'stop_completed')
        self.assertEqual(revision_action(True, ['unknown'], good, 0), 'revise_once')
        self.assertEqual(revision_action(True, ['unknown'], good, 1), 'stop_unresolved_budget')
        self.assertEqual(revision_action(False, [], [], 0), 'stop_not_admitted')
        self.assertEqual(revision_action(True, ['pass'], [{'reach': True, 'observation': False}], 0), 'revise_once')

    def test_reach_without_observation_does_not_pass_audit(self):
        unit = {'unit_id': 'U1', 'qualified_function': 'select_proxy', 'path': 'requests/utils.py', 'base': {'required_lines': [10]}}
        record = {'status': 'pass', 'observations': [], 'trace': [
            {'path': 'requests/utils.py', 'function': 'select_proxy', 'event': 'line', 'line': 10},
            {'path': 'requests/utils.py', 'function': 'select_proxy', 'event': 'return', 'return_value': None},
        ]}
        audit = assess_evidence(record, unit, 'base')
        self.assertTrue(audit['reach'])
        self.assertFalse(audit['observation'])

    def test_target_exception_is_observed_without_return(self):
        unit = {'unit_id': 'U1', 'qualified_function': 'select_proxy', 'path': 'requests/utils.py', 'base': {'required_lines': [10]}}
        exception = {'type': 'NameError', 'message': 'unbound'}
        record = {'status': 'fail', 'observations': [{'label': 'target_exception', 'value': exception}], 'trace': [
            {'path': 'requests/utils.py', 'function': 'select_proxy', 'event': 'line', 'line': 10},
            {'path': 'requests/utils.py', 'function': 'select_proxy', 'event': 'exception', 'exception': exception},
        ]}
        audit = assess_evidence(record, unit, 'base')
        self.assertTrue(audit['reach'])
        self.assertTrue(audit['observation'])

    def test_u2_exception_still_requires_the_second_cached_call(self):
        unit = {'unit_id': 'U2', 'qualified_function': 'HTTPAdapter.proxy_manager_for',
                'path': 'requests/adapters.py', 'base': {'required_lines': [10]}}
        exception = {'type': 'KeyError', 'message': 'proxy'}
        common = {'path': 'requests/adapters.py', 'function': 'proxy_manager_for', 'call_id': 1}
        record = {'status': 'fail', 'observations': [{'label': 'target_exception', 'value': exception}], 'trace': [
            {**common, 'event': 'call', 'line': 8, 'locals': {'cache_present': False}},
            {**common, 'event': 'line', 'line': 10},
            {**common, 'event': 'exception', 'line': 10, 'exception': exception},
        ]}
        audit = assess_evidence(record, unit, 'base')
        self.assertFalse(audit['reach'], 'An exception cannot bypass the declared cached-call scenario')

    def test_u2_witness_must_be_in_the_second_call(self):
        unit = {'unit_id': 'U2', 'qualified_function': 'HTTPAdapter.proxy_manager_for',
                'path': 'requests/adapters.py', 'base': {'required_lines': [10]}}
        common = {'path': 'requests/adapters.py', 'function': 'proxy_manager_for'}
        observations = [{'label': 'cache_present_before_first', 'value': False},
                        {'label': 'cache_present_before_second', 'value': True},
                        {'label': 'first_proxy_authorization', 'value': 'Basic first'},
                        {'label': 'second_proxy_authorization', 'value': 'Basic second'}]
        trace = [
            {**common, 'call_id': 1, 'event': 'call', 'line': 8, 'locals': {'cache_present': False}},
            {**common, 'call_id': 1, 'event': 'line', 'line': 10},
            {**common, 'call_id': 1, 'event': 'return', 'line': 12,
             'return_value': {'type': 'Manager', 'proxy_headers': {'Proxy-Authorization': 'Basic first'}}},
            {**common, 'call_id': 2, 'event': 'call', 'line': 8, 'locals': {'cache_present': True}},
            {**common, 'call_id': 2, 'event': 'return', 'line': 12,
             'return_value': {'type': 'Manager', 'proxy_headers': {'Proxy-Authorization': 'Basic second'}}},
        ]
        record = {'status': 'pass', 'observations': observations, 'trace': trace}
        audit = assess_evidence(record, unit, 'base')
        self.assertTrue(audit['observation'])
        self.assertFalse(audit['reach'])
        trace.insert(-1, {**common, 'call_id': 2, 'event': 'line', 'line': 10})
        self.assertTrue(assess_evidence(record, unit, 'base')['reach'])

    def test_u2_exception_observation_must_match_second_call(self):
        unit = {'unit_id': 'U2', 'qualified_function': 'HTTPAdapter.proxy_manager_for',
                'path': 'requests/adapters.py', 'base': {'required_lines': [10]}}
        exception = {'type': 'TypeError', 'message': 'synthetic operation error'}
        common = {'path': 'requests/adapters.py', 'function': 'proxy_manager_for'}
        exception_event = {**common, 'call_id': 1, 'event': 'exception', 'line': 10, 'exception': exception}
        record = {'status': 'fail', 'observations': [
            {'label': 'cache_present_before_first', 'value': False},
            {'label': 'cache_present_before_second', 'value': True},
            {'label': 'target_exception', 'value': exception},
        ], 'trace': [
            {**common, 'call_id': 1, 'event': 'call', 'line': 8, 'locals': {'cache_present': False}},
            exception_event,
            {**common, 'call_id': 2, 'event': 'call', 'line': 8, 'locals': {'cache_present': True}},
            {**common, 'call_id': 2, 'event': 'line', 'line': 10},
        ]}
        audit = assess_evidence(record, unit, 'base')
        self.assertTrue(audit['reach'])
        self.assertFalse(audit['observation'])
        record['trace'].remove(exception_event)
        record['trace'].append({**exception_event, 'call_id': 2})
        self.assertTrue(assess_evidence(record, unit, 'base')['observation'])


if __name__ == '__main__':
    unittest.main()
