"""Real native C observations and conservative helper failure attribution."""
import hashlib
import json
from pathlib import Path
import platform
import sys
import tempfile
import unittest

from repair_comparison.execution import ScenarioExecutor, build_support_manifest


@unittest.skipUnless(platform.system() == 'Darwin' and Path('/usr/bin/xcrun').is_file(), 'Frozen macOS toolchain required')
class NativeCSupportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manifest = build_support_manifest()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.checkout = self.root / 'checkout'
        self.checkout.mkdir()
        self.write('x * x')
        self.executor = self.make_executor()

    def write(self, expression):
        (self.checkout / 'operation.py').write_text('def expression():\n    return ' + repr(expression) + '\n')

    def make_executor(self, manifest=None, maximum=60):
        return ScenarioExecutor({'original': self.checkout, 'candidate': self.checkout}, sys.executable,
                                self.root / ('output-' + str(len(list(self.root.glob('output-*'))))),
                                engineering_native=True, max_processes=maximum,
                                support_manifest=manifest or self.manifest)

    def scenario(self, body, expected=True):
        return {'version_id': 'support-v1', 'source':
                'from operation import expression\nfrom comparison_support import evaluate_c, run_c\n'
                'def test_scenario(observe):\n' + ''.join('    ' + line + '\n' for line in body.splitlines()),
                'trace_targets': [{'target_id': 'expression-entry', 'path': 'operation.py',
                                   'symbol': 'expression', 'lines': []}],
                'properties': [{'property_id': 'behavior', 'expected': expected,
                                'target_ids': ['expression-entry'], 'requires_success': True}]}

    def execute(self, body, expected=True, executor=None):
        return (executor or self.executor)(self.scenario(body, expected), 'candidate', 1, 'final')

    def test_actual_c_ternary_evaluates_both_branches_and_counts_all_launches(self):
        self.write('x == 0.0 ? 1.0 : sin(x) / x')
        result = self.execute("r = evaluate_c(expression(), [{'x': 0.0}, {'x': 1.0}])\n"
                              "observe('behavior', r['ok'] and r['values'][0] == 1.0 and 0.84 < r['values'][1] < 0.85)")
        self.assertEqual(result['status'], 'pass', result)
        self.assertEqual(result['process_count'], 5)
        self.assertEqual(self.executor.processes, 5)
        self.assertTrue(result['execution_support']['control_passed'])
        self.assertEqual(len(result['execution_support']['processes']), 4)
        self.assertEqual(result['operation_targets_reached'], [])
        self.assertEqual(result['function_targets_reached'], ['expression-entry'])

    def test_long_double_is_native_and_decimal_observation_is_preserved(self):
        self.write('(1.0L / 3.0L) * x')
        result = self.execute("r = evaluate_c(expression(), [{'x': 3.0}], ctype='long double')\n"
                              "observe('behavior', r['ok'] and abs(r['values'][0] - 1.0) < 1e-15)")
        self.assertEqual(result['status'], 'pass', result)
        processes = result['execution_support']['processes']
        text = Path(processes[2]['source_path']).read_text()
        self.assertIn('long double x = 3.0L;', text)
        self.assertIn('(1.0L / 3.0L) * x', text)

    def test_valid_equivalent_c_layouts_pass_the_same_behavioral_observation(self):
        for expression in ('(x)*(x)', '((x) * ( x ))', '(x < 0 ? -x : x) * (x < 0 ? -x : x)'):
            self.write(expression)
            result = self.execute("r = evaluate_c(expression(), [{'x': -3.0}])\n"
                                  "observe('behavior', r['ok'] and r['values'] == [9.0])")
            self.assertEqual(result['status'], 'pass', result)

    def test_compilation_failure_preserves_diagnostic_after_control(self):
        self.write('missing_c_function(x)')
        result = self.execute("r = evaluate_c(expression(), [{'x': 1.0}])\nobserve('behavior', r['ok'])")
        self.assertEqual(result['status'], 'fail', result)
        self.assertTrue(result['execution_support']['control_passed'])
        self.assertEqual(result['process_count'], 4)
        compile_record = result['execution_support']['processes'][-1]
        self.assertNotEqual(compile_record['exit_status'], 0)
        self.assertIn('missing_c_function', compile_record['stderr'])

    def test_failed_compiler_control_remains_environment_unknown(self):
        manifest = dict(self.manifest, compiler='/usr/bin/false',
                        compiler_sha256=hashlib.sha256(Path('/usr/bin/false').read_bytes()).hexdigest())
        manifest.pop('manifest_sha256')
        manifest['manifest_sha256'] = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()
        executor = self.make_executor(manifest)
        result = self.execute("r = evaluate_c(expression(), [{'x': 1.0}])\nobserve('behavior', r['ok'])", executor=executor)
        self.assertEqual(result['status'], 'unknown', result)
        self.assertEqual(result['kind'], 'execution_support_HelperEnvironmentError')
        self.assertFalse(result['execution_support']['control_passed'])
        self.assertEqual(result['process_count'], 2)

    def test_malformed_argument_fixture_remains_unknown(self):
        result = self.execute("r = evaluate_c(expression(), [{'x': float('inf')}])\nobserve('behavior', r['ok'])")
        self.assertEqual(result['status'], 'unknown', result)
        self.assertEqual(result['kind'], 'execution_support_HelperInputError')
        self.assertEqual(result['process_count'], 1)

    def test_floating_division_by_zero_records_native_nonfinite_not_python_error(self):
        self.write('1.0 / x')
        result = self.execute("r = evaluate_c(expression(), [{'x': 0.0}])\nobserve('behavior', r['ok'] and r['values'] == ['inf'])")
        self.assertEqual(result['status'], 'pass', result)

    def test_native_signal_from_full_program_is_unclassified_unknown(self):
        result = self.execute("expression()\nr = run_c('#include <signal.h>\\nint main(void) { raise(SIGFPE); return 0; }')\n"
                              "observe('behavior', r['ok'])")
        self.assertEqual(result['status'], 'unknown', result)
        self.assertEqual(result['kind'], 'execution_support_HelperEnvironmentError')
        self.assertEqual(result['process_count'], 5)

    def test_second_call_is_unknown_without_exceeding_process_cap(self):
        result = self.execute("r = evaluate_c(expression(), [{'x': 1.0}])\n"
                              "r = evaluate_c(expression(), [{'x': 2.0}])\nobserve('behavior', r['ok'])")
        self.assertEqual(result['status'], 'unknown', result)
        self.assertEqual(result['kind'], 'execution_support_HelperLimitError')
        self.assertEqual(result['process_count'], 5)

    def test_budget_reserves_whole_helper_before_worker_start(self):
        executor = self.make_executor(maximum=4)
        with self.assertRaisesRegex(RuntimeError, 'budget exhausted'):
            self.execute("observe('behavior', bool(expression()))", executor=executor)
        self.assertEqual(executor.processes, 0)

    def test_missing_helper_receipt_charges_conservative_bound(self):
        result = self.execute("expression()\nimport os\nfrom pathlib import Path\n"
                              "Path('c-support/receipt.json').unlink()\nos._exit(0)")
        self.assertEqual(result['status'], 'unknown', result)
        self.assertEqual(result['process_count'], 5)
        self.assertEqual(result['process_accounting'], 'conservative_missing_helper_receipt_upper_bound')

    def test_unused_helper_has_zero_nested_processes(self):
        result = self.execute("observe('behavior', bool(expression()))")
        self.assertEqual(result['status'], 'pass', result)
        self.assertEqual(result['process_count'], 1)

    def test_catching_fixture_or_limit_error_cannot_create_candidate_failure(self):
        result = self.execute("expression()\ntry:\n    evaluate_c('x', [{'x': float('inf')}])\n"
                              "except Exception:\n    observe('behavior', False)")
        self.assertEqual(result['status'], 'unknown', result)
        self.assertEqual(result['kind'], 'execution_support_HelperInputError')
        self.assertFalse(result['valid'])
        self.assertEqual(result['process_count'], 1)

    def test_program_timeout_is_unknown_and_records_four_launches(self):
        result = self.execute("expression()\nr = run_c('int main(void) { for (;;) {} }')\nobserve('behavior', r['ok'])")
        self.assertEqual(result['status'], 'unknown', result)
        self.assertEqual(result['kind'], 'execution_support_HelperLimitError')
        self.assertEqual(result['process_count'], 5)
        self.assertEqual(result['execution_support']['processes'][-1]['status'], 'timeout')

    def test_program_output_limit_is_unknown_and_retains_bounded_logs(self):
        result = self.execute("expression()\nr = run_c('#include <stdio.h>\\nint main(void) { for (;;) puts(\"output-limit\"); }')\n"
                              "observe('behavior', r['ok'])")
        self.assertEqual(result['status'], 'unknown', result)
        self.assertEqual(result['kind'], 'execution_support_HelperLimitError')
        self.assertEqual(result['process_count'], 5)
        self.assertLessEqual(Path(result['execution_support']['processes'][-1]['stdout_path']).stat().st_size, 262144)


if __name__ == '__main__':
    unittest.main()
