"""Synthetic checks for the versioned IPv4 fixture; no candidate executions."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import patch

from scripts import structured_probe_worker as original
from scripts import structured_probe_worker_r1 as revision


WORKER = Path(revision.__file__).resolve()


class StructuredProbeWorkerRevisionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="structured-worker-r1-unit-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.checkout = self.root / "checkout"
        package = self.checkout / "requests"
        package.mkdir(parents=True)
        # Mimic the dependency feature probe, including its caught bind error.
        # This source is synthetic and never imports an installed Requests.
        (package / "__init__.py").write_text(textwrap.dedent('''\
            import socket
            __version__ = "synthetic-ipv6-probe"
            feature_probe_entered = False
            detected_ipv6 = False
            if socket.has_ipv6:
                feature_probe_entered = True
                probe_socket = None
                try:
                    probe_socket = socket.socket(socket.AF_INET6)
                    probe_socket.bind(("::1", 0))
                    detected_ipv6 = True
                except Exception:
                    pass
                finally:
                    if probe_socket is not None:
                        probe_socket.close()
        '''))
        self.tests = self.root / "synthetic_probe.py"
        self.output = self.root / "result.json"

    def execute(self, source):
        self.tests.write_text(textwrap.dedent(source))
        env = dict(os.environ, PYTHONPATH=str(self.checkout), PYTHONDONTWRITEBYTECODE="1", PYTHONHASHSEED="0")
        process = subprocess.run(
            [sys.executable, str(WORKER), "--checkout", str(self.checkout), "--tests", str(self.tests),
             "--function", "test_synthetic", "--output", str(self.output)],
            cwd=self.root, env=env, capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        return json.loads(self.output.read_text())

    def test_import_feature_probe_is_skipped_and_fixture_is_observable(self):
        record = self.execute('''
            import requests
            import socket
            def test_synthetic():
                observe("ipv6_flag_during_test", socket.has_ipv6)
                observe("feature_probe_entered", requests.feature_probe_entered)
                assert socket.has_ipv6 is False
                assert requests.feature_probe_entered is False
        ''')
        self.assertEqual(record["status"], "pass")
        self.assertFalse(record["network_guard_triggered"])
        self.assertEqual(record["network_guard_count"], 0)
        self.assertEqual(record["observations"], [
            {"label": "ipv6_flag_during_test", "value": False},
            {"label": "feature_probe_entered", "value": False},
        ])
        policy = record["fixture_policy"]
        self.assertEqual(policy["name"], "ipv4_only_disable_import_time_ipv6_probe")
        self.assertEqual(policy["socket_has_ipv6_original"], socket.has_ipv6)
        self.assertFalse(policy["socket_has_ipv6_during_probe"])
        self.assertTrue(policy["socket_has_ipv6_restored"])
        self.assertEqual(record["environment"]["dependencies"]["requests"]["version"], "synthetic-ipv6-probe")

    def test_direct_ipv4_bind_remains_unknown_even_when_error_is_caught(self):
        record = self.execute('''
            import socket
            def test_synthetic():
                sock = socket.socket(socket.AF_INET)
                try:
                    try:
                        sock.bind(("127.0.0.1", 0))
                    except RuntimeError as error:
                        assert "STRUCTURED_PROBE_NETWORK_BLOCKED" in str(error)
                        raise AssertionError("must not become a patch failure")
                    raise AssertionError("bind should be blocked")
                finally:
                    sock.close()
        ''')
        self.assertEqual((record["status"], record["kind"]), ("unknown", "network_guard"))
        self.assertEqual(record["network_guard_operations"], ["socket.socket.bind"])
        self.assertEqual(record["network_guard_count"], 1)
        self.assertEqual(record["exception"]["type"], "AssertionError")
        self.assertTrue(record["fixture_policy"]["socket_has_ipv6_restored"])

    def test_wrapper_restores_ipv6_flag_and_does_not_replace_original_on_import(self):
        self.assertIs(original.run_probe, revision._ORIGINAL_RUN_PROBE)

        def simulated_run(checkout, tests, function):
            self.assertFalse(socket.has_ipv6)
            return {"status": "pass"}

        with patch.object(socket, "has_ipv6", True), patch.object(revision, "_ORIGINAL_RUN_PROBE", simulated_run):
            result = revision.run_probe("checkout", "tests", "function")
            self.assertTrue(socket.has_ipv6)
            self.assertTrue(result["fixture_policy"]["socket_has_ipv6_original"])

        with patch.object(socket, "has_ipv6", True), patch.object(revision, "_ORIGINAL_RUN_PROBE", side_effect=RuntimeError("synthetic harness error")):
            with self.assertRaisesRegex(RuntimeError, "synthetic harness error"):
                revision.run_probe("checkout", "tests", "function")
            self.assertTrue(socket.has_ipv6)

    def test_main_uses_wrapper_without_recursive_dispatch_and_restores_hook(self):
        initial = original.run_probe

        def simulated_main():
            self.assertIs(original.run_probe, revision.run_probe)
            return original.run_probe("checkout", "tests", "function")

        with patch.object(revision, "_ORIGINAL_RUN_PROBE", return_value={"status": "pass"}) as probe:
            with patch.object(original, "main", side_effect=simulated_main):
                result = revision.main()
        probe.assert_called_once_with("checkout", "tests", "function")
        self.assertEqual(result["status"], "pass")
        self.assertIs(original.run_probe, initial)


if __name__ == "__main__":
    unittest.main()
