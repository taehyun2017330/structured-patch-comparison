"""Synthetic process checks; these never execute generated pilot assertions."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from scripts import run_midterm_tests as runner
from scripts.run_midterm_tests import run_artifact, stable
from scripts.selection import IncompleteSelectionError, select_candidate


class MidtermProcessTests(unittest.TestCase):
    def setUp(self):
        # Exercise the unchanged runner with this test session's interpreter.
        # The experiment's pinned virtualenv is intentionally not required.
        interpreter = patch.object(runner, 'PYTHON', Path(sys.executable))
        interpreter.start()
        self.addCleanup(interpreter.stop)
        self.temporary = tempfile.TemporaryDirectory(prefix='midterm-runner-unit-')
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)

    def execute(self, body, timeout=2):
        artifact = self.directory / 'synthetic.py'
        artifact.write_text('def test_synthetic():\n' + '\n'.join('    ' + line for line in body.splitlines()) + '\n')
        return run_artifact(artifact, 'test_synthetic', self.directory, self.directory / 'run', timeout=timeout)

    def test_pass_and_ssl_import_survive_network_patch(self):
        record = self.execute('import ssl\nassert ssl.SSLSocket is not None')
        self.assertEqual(record['result']['status'], 'pass')
        self.assertEqual(record['returncode'], 0)

    def test_assertion_is_failure(self):
        record = self.execute('assert False, "synthetic assertion"')
        self.assertEqual(record['result'], {'status': 'fail', 'kind': 'assertion'})

    def test_other_exception_is_inconclusive(self):
        record = self.execute('raise ValueError("synthetic infrastructure error")')
        self.assertEqual(record['result']['status'], 'error')
        self.assertEqual(record['result']['kind'], 'ValueError')
        test = {'test_id': 't', 'validity': {'status': 'valid', 'reason': 'synthetic', 'independent_of_outcomes': True},
                'outcomes': {'a': record['result']['status'], 'b': 'pass'}}
        with self.assertRaises(IncompleteSelectionError):
            select_candidate(['a', 'b'], [test])

    def test_network_is_blocked_before_dns(self):
        record = self.execute('import socket\nsocket.getaddrinfo("example.invalid", 443)')
        self.assertEqual(record['result']['status'], 'error')
        self.assertEqual(record['result']['kind'], 'RuntimeError')
        self.assertEqual(record['result']['message'], 'OFFLINE_NETWORK_BLOCKED')

    def test_timeout_kills_process_and_is_error(self):
        record = self.execute('import time\ntime.sleep(5)', timeout=0.2)
        self.assertTrue(record['timeout'])
        self.assertEqual(record['result'], {'status': 'error', 'kind': 'timeout'})
        self.assertLess(record['elapsed_seconds'], 2)
        with self.assertRaises(ProcessLookupError):
            os.kill(record['pid'], 0)

    def test_unstable_repeats_are_error(self):
        self.assertEqual(stable([{'result': {'status': 'pass'}}, {'result': {'status': 'fail'}}]), 'error')

    def test_existing_evidence_is_never_overwritten(self):
        self.execute('assert True')
        with self.assertRaisesRegex(RuntimeError, 'overwrite'):
            self.execute('assert False')


if __name__ == '__main__':
    unittest.main()
