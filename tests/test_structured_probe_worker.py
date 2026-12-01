"""Worker contract checks using only temporary, synthetic Requests packages."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest


WORKER = Path(__file__).resolve().parents[1] / "scripts" / "structured_probe_worker.py"


class StructuredProbeWorkerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="structured-worker-unit-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.checkout = self.root / "checkout"
        package = self.checkout / "requests"
        package.mkdir(parents=True)
        (package / "__init__.py").write_text('__version__ = "synthetic-1"\n')
        (package / "utils.py").write_text(textwrap.dedent('''\
            def select_proxy(url, proxies):
                proxy = proxies.get("https")
                if url == "raise":
                    raise ValueError("synthetic target exception")
                return proxy

            def unrelated():
                return "not traced"
        '''))
        (package / "adapters.py").write_text(textwrap.dedent('''\
            class Manager:
                def __init__(self, headers):
                    self.proxy_headers = dict(headers)
                    self.secret = "must never be recorded"

            class HTTPAdapter:
                def __init__(self):
                    self.proxy_manager = {}
                    self.secret = "must never be recorded"

                def proxy_headers(self, proxy):
                    proxy_headers = {"X-Synthetic": "value"}
                    return proxy_headers

                def proxy_manager_for(self, proxy):
                    if proxy in self.proxy_manager:
                        manager = self.proxy_manager[proxy]
                    else:
                        proxy_headers = self.proxy_headers(proxy)
                        manager = Manager(proxy_headers)
                        self.proxy_manager[proxy] = manager
                    return manager
        '''))
        self.tests = self.root / "probe.py"
        self.output = self.root / "result.json"

    def execute(self, source, extra_pythonpath=None):
        self.tests.write_text(textwrap.dedent(source))
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONHASHSEED="0")
        env["PYTHONPATH"] = str(extra_pythonpath or self.checkout)
        process = subprocess.run(
            [sys.executable, str(WORKER), "--checkout", str(self.checkout),
             "--tests", str(self.tests), "--function", "test_synthetic", "--output", str(self.output)],
            cwd=self.root, env=env, capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        return json.loads(self.output.read_text())

    def test_target_trace_observations_headers_and_call_ids(self):
        record = self.execute('''
            import requests
            from requests.utils import select_proxy, unrelated
            from requests.adapters import HTTPAdapter

            # Module initialization is deliberately outside the target trace.
            select_proxy("module", {"https": "module-proxy"})

            def test_synthetic():
                proxy = select_proxy("https://example.invalid", {"https": "http://proxy.invalid"})
                adapter = HTTPAdapter()
                first = adapter.proxy_manager_for(proxy)
                second = adapter.proxy_manager_for(proxy)
                unrelated()
                observe("chosen_proxy", proxy)
                observe("same_manager", first is second)
                observe("headers", first.proxy_headers)
                assert first is second
        ''')
        self.assertEqual(record["status"], "pass")
        self.assertEqual(record["observations"], [
            {"label": "chosen_proxy", "value": "http://proxy.invalid"},
            {"label": "same_manager", "value": True},
            {"label": "headers", "value": {"X-Synthetic": "value"}},
        ])
        self.assertEqual(record["call_counts"], {
            "requests/utils.py:select_proxy": 1,
            "requests/adapters.py:proxy_manager_for": 2,
            "requests/adapters.py:proxy_headers": 1,
        })
        calls = [event for event in record["trace"] if event["event"] == "call"]
        self.assertEqual([event["call_id"] for event in calls], [1, 2, 3, 4])
        self.assertEqual(set(event["event"] for event in record["trace"]), {"call", "line", "return"})
        for event in record["trace"]:
            self.assertIn(event["path"], ("requests/utils.py", "requests/adapters.py"))
            self.assertIsInstance(event["line"], int)
        manager_calls = [event for event in calls if event["function"] == "proxy_manager_for"]
        self.assertFalse(manager_calls[0]["locals"]["cache_present"])
        self.assertTrue(manager_calls[1]["locals"]["cache_present"])
        self.assertEqual(manager_calls[1]["locals"]["cached_manager"]["proxy_headers"], {"X-Synthetic": "value"})
        returns = [event for event in record["trace"] if event["event"] == "return"]
        proxy_return = next(event for event in returns if event["function"] == "select_proxy")
        self.assertEqual(proxy_return["return_value"], "http://proxy.invalid")
        manager_returns = [event for event in returns if event["function"] == "proxy_manager_for"]
        self.assertEqual([event["return_value"]["proxy_headers"] for event in manager_returns],
                         [{"X-Synthetic": "value"}, {"X-Synthetic": "value"}])
        self.assertNotIn("must never be recorded", json.dumps(record))
        self.assertTrue(record["line_sets"]["requests/utils.py:select_proxy"])
        self.assertEqual(record["environment"]["dependencies"]["requests"]["version"], "synthetic-1")
        self.assertEqual(Path(record["package_import_path"]).resolve(), (self.checkout / "requests" / "__init__.py").resolve())
        self.assertFalse(list(self.checkout.rglob("*.pyc")))

    def test_assertion_failure_has_traceback_but_target_exception_is_unknown(self):
        assertion = self.execute('''
            def test_synthetic():
                assert False, "synthetic assertion"
        ''')
        self.assertEqual((assertion["status"], assertion["kind"]), ("fail", "assertion"))
        self.assertEqual(assertion["exception"]["type"], "AssertionError")
        self.assertEqual(assertion["exception"]["traceback"][-1]["function"], "test_synthetic")
        self.output.unlink()
        error = self.execute('''
            from requests.utils import select_proxy
            def test_synthetic():
                select_proxy("raise", {})
        ''')
        self.assertEqual((error["status"], error["kind"]), ("unknown", "ValueError"))
        event = next(item for item in error["trace"] if item["event"] == "exception")
        self.assertEqual(event["exception"], {"type": "ValueError", "message": "synthetic target exception"})
        self.assertEqual(error["exception"]["traceback"][-1]["path"], "requests/utils.py")

    def test_module_assertion_and_missing_function_are_harness_unknown(self):
        record = self.execute('assert False, "module assertion"\n')
        self.assertEqual((record["status"], record["phase"]), ("unknown", "harness"))
        self.assertEqual(record["trace"], [])
        self.output.unlink()
        record = self.execute('test_synthetic = 7\n')
        self.assertEqual((record["status"], record["kind"]), ("unknown", "HarnessError"))

    def test_import_failure_and_async_test_are_unknown(self):
        init = self.checkout / "requests" / "__init__.py"
        init.write_text('raise AssertionError("synthetic import failure")\n')
        record = self.execute('def test_synthetic(): pass\n')
        self.assertEqual((record["status"], record["phase"]), ("unknown", "import"))
        self.output.unlink()
        init.write_text('__version__ = "synthetic-1"\n')
        record = self.execute('async def test_synthetic(): assert False\n')
        self.assertEqual((record["status"], record["kind"]), ("unknown", "HarnessError"))

    def test_observations_are_snapshots_and_repeated_records_are_stable(self):
        source = '''
            from requests.utils import select_proxy
            def test_synthetic():
                value = {"headers": {"X-Synthetic": "initial"}, "opaque": object()}
                observe("before", value)
                value["headers"]["X-Synthetic"] = "changed"
                select_proxy("url", {"https": "proxy"})
        '''
        first = self.execute(source)
        self.assertEqual(first["observations"][0]["value"], {
            "headers": {"X-Synthetic": "initial"}, "opaque": {"type": "object"}})
        self.output.unlink()
        second = self.execute(source)
        self.assertEqual(first, second)

    def test_checkout_precedes_pythonpath_and_wrong_import_is_rejected(self):
        wrong = self.root / "wrong"
        (wrong / "requests").mkdir(parents=True)
        marker = self.root / "wrong-imported"
        (wrong / "requests" / "__init__.py").write_text(
            "from pathlib import Path\nPath(%r).touch()\n" % str(marker))
        record = self.execute('''
            import requests
            def test_synthetic():
                assert requests.__version__ == "synthetic-1"
        ''', extra_pythonpath=wrong)
        self.assertEqual(record["status"], "pass")
        self.assertFalse(marker.exists())
        self.output.unlink()
        (self.checkout / "requests").rename(self.checkout / "hidden_requests")
        record = self.execute('''
            def test_synthetic():
                raise AssertionError("must never execute")
        ''', extra_pythonpath=wrong)
        self.assertEqual((record["status"], record["phase"]), ("unknown", "import"))
        self.assertFalse(marker.exists(), "wrong package must be rejected before importing it")

    def test_network_guard_retains_socket_class_and_overrides_caught_assertion(self):
        record = self.execute('''
            import socket
            import ssl
            def test_synthetic():
                assert isinstance(socket.socket, type)
                assert issubclass(ssl.SSLSocket, socket.socket)
                try:
                    socket.getaddrinfo("example.invalid", 443)
                except RuntimeError as error:
                    assert "STRUCTURED_PROBE_NETWORK_BLOCKED" in str(error)
                    raise AssertionError("network absence is not a patch failure")
        ''')
        self.assertEqual((record["status"], record["kind"]), ("unknown", "network_guard"))
        self.assertTrue(record["network_guard_triggered"])
        self.assertEqual(record["network_guard_operations"], ["socket.getaddrinfo"])
        self.assertEqual(record["exception"]["type"], "AssertionError")

    def test_all_required_network_entrypoints_are_blocked(self):
        record = self.execute('''
            import socket
            def test_synthetic():
                operations = [socket.create_connection, socket.getaddrinfo]
                sock = socket.socket()
                try:
                    operations.extend(getattr(sock, name) for name in
                                      ("connect", "connect_ex", "sendto", "bind", "listen", "accept"))
                    if hasattr(sock, "sendmsg"):
                        operations.append(sock.sendmsg)
                    for operation in operations:
                        try:
                            operation()
                        except RuntimeError as error:
                            assert "STRUCTURED_PROBE_NETWORK_BLOCKED" in str(error)
                        else:
                            raise AssertionError("network operation was not blocked")
                finally:
                    sock.close()
        ''')
        self.assertEqual((record["status"], record["kind"]), ("unknown", "network_guard"))
        self.assertGreaterEqual(record["network_guard_count"], 8)
        self.assertNotIn("exception", record)

    def test_trace_overflow_is_unknown_even_when_caught(self):
        (self.checkout / "requests" / "utils.py").write_text(textwrap.dedent('''\
            def select_proxy(url, proxies):
                proxy = None
                try:
                    for unused in range(3000):
                        proxy = url
                except RuntimeError:
                    raise AssertionError("caught trace limit")
                return proxy
        '''))
        record = self.execute('''
            from requests.utils import select_proxy
            def test_synthetic():
                select_proxy("proxy", {})
        ''')
        self.assertEqual((record["status"], record["kind"]), ("unknown", "trace_overflow"))
        self.assertEqual(len(record["trace"]), 2000)
        self.assertTrue(record["trace_overflow"])

    def test_existing_output_is_not_overwritten_and_test_is_not_run(self):
        marker = self.root / "executed"
        self.output.write_text("frozen evidence\n")
        self.tests.write_text("from pathlib import Path\nPath(%r).touch()\n" % str(marker))
        process = subprocess.run(
            [sys.executable, str(WORKER), "--checkout", str(self.checkout), "--tests", str(self.tests),
             "--function", "test_synthetic", "--output", str(self.output)],
            cwd=self.root, capture_output=True, text=True, timeout=10,
        )
        self.assertNotEqual(process.returncode, 0)
        self.assertEqual(self.output.read_text(), "frozen evidence\n")
        self.assertFalse(marker.exists())


if __name__ == "__main__":
    unittest.main()
