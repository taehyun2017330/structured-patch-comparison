"""Transport boundaries and configuration; these tests make no model requests."""
from pathlib import Path
import json
import tempfile
import unittest
from unittest.mock import patch

from repair_comparison.provider import CodexProvider, cli_arguments, provider_profile, event_problems, DISABLED_FEATURES, clock_state, emitted_identifiers
from repair_comparison import schemas
from repair_comparison.wire import WireError


class ProviderConfigurationTests(unittest.TestCase):
    def make_provider(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        return CodexProvider({'model': 'gpt-6-astra', 'reasoning_effort': 'high',
                              'cli': __file__, 'codex_home': temp.name},
                             Path(temp.name)/'output',
                             {'max_calls': 8, 'max_total_tokens': 250000,
                              'run_timeout_seconds': 600, 'max_context_bytes': 200000},
                             boundary_verified=True)

    def test_preferences_only_add_exact_read_operations(self):
        with patch('repair_comparison.provider.profile', return_value='BASE\n'), \
                patch('repair_comparison.provider.os.getuid', return_value=501):
            result = provider_profile(['/public'], ['/out'])
        self.assertIn('(preference-domain "com.openai.codex")', result)
        self.assertIn('(ipc-posix-name "apple.cfprefs.501v1")', result)
        self.assertIn('(ipc-posix-name "apple.cfprefs.daemonv1")', result)
        self.assertIn('(ipc-posix-name "apple.shm.notification_center")', result)
        self.assertNotIn('write', result)
        self.assertNotIn('file-read', result)
        self.assertNotIn('ipc-posix-name-prefix', result)

    def test_no_shared_daemon_or_external_context_features(self):
        argv = cli_arguments(Path('/cli'), Path('/packet'))
        self.assertEqual(argv[:3], ['/cli', '--no-daemon', 'exec'])
        self.assertIn('--ignore-user-config', argv)
        self.assertIn('--ignore-rules', argv)
        self.assertIn('--strict-config', argv)
        self.assertNotIn('tools.view_image=false', argv)
        self.assertIn('web_search="disabled"', argv)
        self.assertIn('approval_policy="never"', argv)
        self.assertIn('model_instructions_file="/packet/model-instructions.txt"', argv)
        self.assertEqual([argv[i+1] for i, x in enumerate(argv) if x == '--disable'],
                         list(DISABLED_FEATURES))

    def test_requested_model_and_effort_are_not_substituted(self):
        argv = cli_arguments(Path('/cli'), Path('/packet'))
        self.assertEqual(argv[argv.index('--model')+1], 'gpt-6-astra')
        self.assertIn('model_reasoning_effort="high"', argv)

    def test_configuration_diagnostics_are_not_tool_events(self):
        events = [{'item': {'type': 'error', 'message': 'configuration warning'}},
                  {'item': {'type': 'agent_message', 'text': '{}'}},
                  {'item': {'type': 'command_execution', 'command': 'bad'}}]
        diagnostics, forbidden = event_problems(events)
        self.assertEqual([x['type'] for x in diagnostics], ['error'])
        self.assertEqual([x['type'] for x in forbidden], ['command_execution'])

    def test_current_cli_usage_keys_include_reasoning_without_double_counting(self):
        provider = CodexProvider.__new__(CodexProvider)
        provider.input_tokens = provider.output_tokens = provider.cached_tokens = 0
        provider.cache_write_tokens = provider.reasoning_tokens = 0
        provider.reasoning_known = provider.usage_complete = True
        self.assertTrue(provider._record_usage({'input_tokens': 5341, 'output_tokens': 200,
                         'reasoning_output_tokens': 150, 'cached_input_tokens': 100,
                         'cache_write_input_tokens': 50}))
        self.assertEqual(provider.input_tokens + provider.output_tokens, 5541)
        self.assertEqual(provider.reasoning_tokens, 150)
        self.assertEqual(provider.cached_tokens, 100)
        self.assertEqual(provider.cache_write_tokens, 50)
        self.assertTrue(provider.reasoning_known)

    def test_first_missing_usage_reports_unknown_totals_not_zero(self):
        provider = self.make_provider()
        provider.calls = 1
        provider.usage_complete = False
        accounting = provider.accounting()
        for field in ('reported_tokens', 'input_tokens', 'output_tokens',
                      'reasoning_tokens', 'cached_input_tokens', 'cache_write_input_tokens'):
            self.assertIsNone(accounting[field], field)
            self.assertEqual(accounting['recorded_token_subtotals_lower_bounds'][field], 0)
        self.assertEqual(accounting['calls'], 1)

    def test_malformed_usage_does_not_partially_increment_accounting(self):
        provider = self.make_provider()
        self.assertFalse(provider._record_usage({'input_tokens': 100, 'output_tokens': 20,
                                                'cached_input_tokens': None}))
        self.assertEqual(provider.input_tokens, 0)
        self.assertEqual(provider.output_tokens, 0)
        self.assertFalse(provider.usage_complete)

    def test_missing_later_usage_preserves_recorded_lower_bounds(self):
        provider = self.make_provider()
        provider.calls = 2
        provider._record_usage({'input_tokens': 100, 'output_tokens': 40,
                                'reasoning_output_tokens': 15, 'cached_input_tokens': 20,
                                'cache_write_input_tokens': 5})
        self.assertFalse(provider._record_usage({}))
        accounting = provider.accounting()
        self.assertEqual(accounting['recorded_token_subtotals_lower_bounds'],
                         {'reported_tokens': 140, 'input_tokens': 100, 'output_tokens': 40,
                          'reasoning_tokens': 15, 'cached_input_tokens': 20,
                          'cache_write_input_tokens': 5})
        self.assertTrue(all(accounting[field] is None for field in
                            accounting['recorded_token_subtotals_lower_bounds']))

    def test_missing_usage_keeps_request_gate_closed_before_any_process(self):
        provider = self.make_provider()
        provider.calls = 1
        provider._record_usage({})
        with patch('repair_comparison.provider.subprocess.Popen') as popen:
            with self.assertRaisesRegex(RuntimeError, 'budget/usage gate closed'):
                provider.request('generate', {}, {})
        popen.assert_not_called()
        self.assertEqual(provider.calls, 1)
        self.assertEqual(list(provider.output.iterdir()), [])

    def test_complete_zero_usage_is_distinct_from_missing_usage(self):
        provider = self.make_provider()
        provider._record_usage({'input_tokens': 0, 'output_tokens': 0,
                                'reasoning_output_tokens': 0, 'cached_input_tokens': 0,
                                'cache_write_input_tokens': 0})
        accounting = provider.accounting()
        self.assertTrue(accounting['usage_complete'])
        for field in accounting['recorded_token_subtotals_lower_bounds']:
            self.assertEqual(accounting[field], 0)

    def test_direct_phase_schema_passed_to_cli_and_raw_output_preserved(self):
        provider = self.make_provider()
        response = {'decision': 'stop', 'reason': 'No tests.\\d "λ"\n', 'tests': [], 'suite_changes': []}
        raw = json.dumps(response, ensure_ascii=False, separators=(',', ':')) + '\n'
        class Finished:
            pid = 99999999
            returncode = 0
            def poll(self): return 0
            def wait(self, timeout): return 0
        def start(*args, **kwargs):
            directory = Path(kwargs['cwd'])
            self.assertEqual(json.loads((directory/'schema.json').read_text()), schemas.GENERATION)
            self.assertNotIn('payload_json', (directory/'prompt.txt').read_text())
            (directory/'last-message.json').write_text(raw)
            kwargs['stdout'].write((json.dumps({'type': 'turn.completed', 'request_id': 'provider-real-id',
                'usage': {'input_tokens': 20, 'output_tokens': 10, 'reasoning_output_tokens': 2}})+'\n').encode())
            kwargs['stdout'].flush()
            return Finished()
        with patch('repair_comparison.provider.subprocess.Popen', side_effect=start), \
             patch('repair_comparison.provider.os.killpg', side_effect=ProcessLookupError):
            result = provider.request('generate', {'instruction': 'fixture'}, schemas.GENERATION)
        self.assertEqual(result, response)
        output = provider.output/'001-generate'
        self.assertEqual((output/'last-message.json').read_text(), raw)
        meta = json.loads((output/'metadata.json').read_text())
        self.assertEqual(meta['status'], 'complete')
        self.assertEqual(meta['provider_request_id'], 'provider-real-id')
        self.assertEqual(meta['accounting']['reported_tokens'], 30)
        self.assertEqual(meta['request_id'], json.loads((output/'request.json').read_text())['client_request_id'])

    def test_unsupported_schema_consumes_no_call(self):
        provider = self.make_provider()
        with patch('repair_comparison.provider.subprocess.Popen') as popen:
            with self.assertRaises(WireError):
                provider.request('generate', {}, {})
        self.assertEqual(provider.calls, 0)
        popen.assert_not_called()

    def test_deadline_is_fixed_not_halved_by_repeated_remaining_time(self):
        self.assertFalse(clock_state(100, 1000, 450, 1350, 600)['deadline_exceeded'])
        self.assertTrue(clock_state(100, 1000, 700, 1600, 600)['deadline_exceeded'])

    def test_sleep_or_clock_jump_is_detected_and_preserves_both_clocks(self):
        state = clock_state(100, 1000, 120, 1800, 600)
        self.assertTrue(state['clock_gap_detected'])
        self.assertTrue(state['deadline_exceeded'])
        self.assertEqual(state['wall_monotonic_gap_seconds'], 780)
        self.assertTrue(clock_state(100, 1000, 120, 900, 600)['clock_gap_detected'])

    def test_identifiers_are_only_explicit_emitted_fields(self):
        self.assertEqual(emitted_identifiers([{'type': 'thread.started', 'thread_id': 't1'},
                         {'request_id': 'r1'}, {'request_id': 'r1'}, {'item': {'id': 'item1'}}]),
                         {'thread_id': ['t1'], 'request_id': ['r1']})

    def test_timeout_without_usage_is_unknown_and_never_retried(self):
        provider = self.make_provider()
        class Running:
            pid = 99999999
            returncode = None
            def poll(self): return None
            def wait(self, timeout): return 0
        normal = {'clock_gap_detected': False, 'deadline_exceeded': False,
                  'wall_elapsed_seconds': 0, 'monotonic_elapsed_seconds': 0}
        expired = {**normal, 'deadline_exceeded': True}
        with patch('repair_comparison.provider.subprocess.Popen', return_value=Running()) as popen, \
             patch('repair_comparison.provider.os.killpg', side_effect=ProcessLookupError), \
             patch('repair_comparison.provider.clock_state', side_effect=[normal, expired]):
            with self.assertRaisesRegex(RuntimeError, 'timeout'):
                provider.request('generate', {}, schemas.GENERATION)
        self.assertEqual(popen.call_count, 1)
        self.assertIsNone(provider.accounting()['reported_tokens'])
        meta = json.loads((provider.output/'001-generate'/'metadata.json').read_text())
        self.assertEqual(meta['status'], 'error')
        self.assertNotIn('usage_recovery', meta)
        with patch('repair_comparison.provider.subprocess.Popen') as subsequent:
            with self.assertRaisesRegex(RuntimeError, 'budget/usage gate closed'):
                provider.request('generate', {}, schemas.GENERATION)
        subsequent.assert_not_called()

    def test_failed_call_records_completed_usage_already_emitted_without_claiming_success(self):
        provider = self.make_provider()
        class Running:
            pid = 99999999
            returncode = None
            def poll(self): return None
            def wait(self, timeout): return 0
        def start(*args, **kwargs):
            kwargs['stdout'].write((json.dumps({'type': 'turn.completed',
                'usage': {'input_tokens': 23, 'output_tokens': 11, 'reasoning_output_tokens': 4}})+'\n{partial').encode())
            kwargs['stdout'].flush()
            return Running()
        normal = {'clock_gap_detected': False, 'deadline_exceeded': False,
                  'wall_elapsed_seconds': 0, 'monotonic_elapsed_seconds': 0}
        expired = {**normal, 'deadline_exceeded': True}
        with patch('repair_comparison.provider.subprocess.Popen', side_effect=start), \
             patch('repair_comparison.provider.os.killpg', side_effect=ProcessLookupError), \
             patch('repair_comparison.provider.clock_state', side_effect=[normal, expired]):
            with self.assertRaisesRegex(RuntimeError, 'timeout'):
                provider.request('generate', {}, schemas.GENERATION)
        self.assertEqual(provider.accounting()['reported_tokens'], 34)
        meta = json.loads((provider.output/'001-generate'/'metadata.json').read_text())
        self.assertEqual(meta['status'], 'error')
        self.assertIn('usage_recovery', meta)
        self.assertEqual(meta['malformed_event_line_numbers'], [2])
        self.assertTrue((provider.output/'001-generate'/'events.jsonl').read_text().endswith('{partial'))


if __name__ == '__main__':
    unittest.main()
