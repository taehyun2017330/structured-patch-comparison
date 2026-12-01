"""Adapter engineering checks using a local fake executable; never real Codex."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest

from repair_pipeline import codex_adapter


ADAPTER = Path(codex_adapter.__file__).resolve()


def event_text(events):
    return "\n".join(json.dumps(event) for event in events) + "\n"


def completed(usage=None):
    return {"type": "turn.completed", "usage": {"input_tokens": 7, "output_tokens": 3} if usage is None else usage}


class CodexAdapterEventTests(unittest.TestCase):
    def test_successful_events_return_exact_usage(self):
        events = [{"type": "thread.started", "thread_id": "fake-thread"},
                  {"type": "item.completed", "item": {"type": "reasoning", "text": "synthetic"}},
                  {"type": "item.completed", "item": {"type": "agent_message", "text": "{}"}},
                  completed({"input_tokens": 7, "cached_input_tokens": 2, "output_tokens": 3})]
        observed, usage = codex_adapter.parse_events(event_text(events))
        self.assertEqual(observed, events)
        self.assertEqual(usage, {"input_tokens": 7, "output_tokens": 3})

    def test_missing_and_invalid_usage_fields_are_rejected(self):
        for usage in ({}, {"input_tokens": 7}, {"input_tokens": -1, "output_tokens": 3},
                      {"input_tokens": True, "output_tokens": 3},
                      {"input_tokens": 7, "output_tokens": "3"},
                      {"input_tokens": 7, "output_tokens": 3.0}):
            with self.subTest(usage=usage), self.assertRaises(ValueError):
                codex_adapter.parse_events(event_text([completed(usage)]))
        with self.assertRaises(ValueError):
            codex_adapter.parse_events(event_text([{"type": "turn.completed"}]))

    def test_every_tool_item_kind_is_rejected(self):
        for item_type in ("command_execution", "file_change", "web_search", "mcp_tool_call",
                          "collab_tool_call", "unknown"):
            with self.subTest(item_type=item_type), self.assertRaisesRegex(ValueError, "forbidden"):
                codex_adapter.parse_events(event_text([
                    {"type": "item.completed", "item": {"type": item_type}}, completed()]))

    def test_failed_or_multiple_or_absent_completed_turns_are_rejected(self):
        for events in ([], [{"type": "turn.failed"}], [completed(), {"type": "turn.failed"}],
                       [completed(), {"type": "error"}], [completed(), completed()]):
            with self.subTest(events=events), self.assertRaises(ValueError):
                codex_adapter.parse_events(event_text(events))

    def test_malformed_json_or_nonobject_events_are_rejected(self):
        for events in ('not-json\n', '[]\n', 'null\n', '"text"\n'):
            with self.subTest(events=events), self.assertRaises(ValueError):
                codex_adapter.parse_events(events)


class CodexAdapterFakeCliTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="codex-adapter-fake-check-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.cli = self.root / "fake-codex"
        self.cli.write_text("#!" + sys.executable + "\n" + textwrap.dedent('''
            import json
            import os
            from pathlib import Path
            import sys

            args = sys.argv[1:]
            def value(flag):
                return args[args.index(flag) + 1]
            prompt = sys.stdin.read()
            schema = json.loads(Path(value("--output-schema")).read_text())
            invocation = {"argv": args, "cwd": str(Path.cwd()), "stdin": prompt, "schema": schema}
            Path(os.environ["FAKE_CLI_INVOCATION"]).write_text(json.dumps(invocation))
            mode = os.environ.get("FAKE_CLI_MODE", "success")
            response = {"decisions": []}
            wrapper = {"payload_json": json.dumps(response)}
            if mode == "malformed_wrapper":
                wrapper["payload_json"] = "not-json"
            Path(value("--output-last-message")).write_text(json.dumps(wrapper))
            events = [{"type": "thread.started", "thread_id": "synthetic-thread"},
                      {"type": "turn.started"},
                      {"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(wrapper)}}]
            if mode == "tool":
                events.append({"type": "item.completed", "item": {"type": "command_execution", "command": "never-executed"}})
            turn = {"type": "turn.completed", "usage": {"input_tokens": 7, "cached_input_tokens": 2, "output_tokens": 3}}
            if mode == "missing_usage":
                turn.pop("usage")
            elif mode == "malformed_usage":
                turn["usage"] = None
            elif mode == "failed_turn":
                turn = {"type": "turn.failed", "error": {"message": "synthetic failure"}}
            events.append(turn)
            for event in events:
                print(json.dumps(event), flush=True)
            print("synthetic CLI diagnostic", file=sys.stderr)
            raise SystemExit(7 if mode == "failed_exit" else 0)
        '''), encoding="utf-8")
        self.cli.chmod(0o755)
        self.counter = 0

    def run_adapter(self, mode="success", packet_model="pinned-synthetic-model"):
        self.counter += 1
        directory = self.root / str(self.counter)
        directory.mkdir()
        logs = directory / "logs"
        logs.mkdir()
        invocation = directory / "invocation.json"
        packet = {"protocol": "difference-to-test-v1", "phase": "discover", "model": packet_model,
                  "instructions": "Synthetic test packet only.", "input": {"issue": "Synthetic issue", "sources": [], "inventory": []},
                  "response_schema": {"type": "object", "properties": {"decisions": {"type": "array"}}, "required": ["decisions"]},
                  "remaining_tokens": 100, "max_response_bytes": 4096, "fresh_context_required": True}
        env = dict(os.environ, PATCH_PIPELINE_CALL_DIR=str(logs), FAKE_CLI_INVOCATION=str(invocation),
                   FAKE_CLI_MODE=mode, PYTHONDONTWRITEBYTECODE="1")
        process = subprocess.run([sys.executable, str(ADAPTER), "--cli", str(self.cli),
                                  "--model", "pinned-synthetic-model", "--reasoning-effort", "high"],
                                 input=json.dumps(packet), text=True, capture_output=True, cwd=directory,
                                 env=env, timeout=10)
        return process, packet, logs, invocation

    def test_command_wrapper_stdin_model_flags_and_saved_logs(self):
        process, packet, logs, invocation_path = self.run_adapter()
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(process.stderr, "")
        envelope = json.loads(process.stdout)
        self.assertEqual(envelope["model"], "pinned-synthetic-model")
        self.assertEqual(envelope["response"], {"decisions": []})
        self.assertEqual(envelope["usage"], {"input_tokens": 7, "output_tokens": 3})
        self.assertIsNone(envelope["cost_usd"])
        metadata = envelope["adapter_metadata"]
        self.assertEqual(metadata["reasoning_effort"], "high")
        self.assertEqual(metadata["cli_sha256"], hashlib.sha256(self.cli.read_bytes()).hexdigest())
        self.assertTrue(metadata["tools_forbidden"])
        invocation = json.loads(invocation_path.read_text())
        argv = invocation["argv"]
        self.assertEqual((argv[0], argv[-1]), ("exec", "-"))
        for flag in ("--ignore-user-config", "--ignore-rules", "--ephemeral", "--skip-git-repo-check", "--json"):
            self.assertIn(flag, argv)
        for flag, expected in (("--model", "pinned-synthetic-model"), ("--sandbox", "read-only"),
                               ("--color", "never"), ("-c", 'model_reasoning_effort="high"')):
            self.assertEqual(argv[argv.index(flag) + 1], expected)
        self.assertEqual(Path(argv[argv.index("--cd") + 1]).resolve(), Path(invocation["cwd"]).resolve())
        self.assertEqual(json.loads(invocation["stdin"].split("\n\n", 1)[1]), packet)
        self.assertNotIn(json.dumps(packet), argv)
        self.assertEqual(invocation["schema"], {"type": "object", "properties": {"payload_json": {"type": "string"}},
                                                "required": ["payload_json"], "additionalProperties": False})
        for filename in ("cli-events.jsonl", "cli-stderr.log", "cli-response.json", "cli-schema.json"):
            self.assertTrue((logs / filename).is_file(), filename)
        self.assertEqual((logs / "cli-stderr.log").read_text(), "synthetic CLI diagnostic\n")
        self.assertEqual(json.loads(json.loads((logs / "cli-response.json").read_text())["payload_json"]), envelope["response"])
        self.assertEqual(metadata["events_sha256"], hashlib.sha256((logs / "cli-events.jsonl").read_bytes()).hexdigest())
        self.assertFalse(Path(invocation["cwd"]).exists(), "Temporary CLI working directory should be removed")

    def test_invalid_usage_tool_activity_failed_turn_and_wrapper_are_rejected_with_logs(self):
        for mode in ("missing_usage", "malformed_usage", "tool", "failed_turn", "malformed_wrapper", "failed_exit"):
            with self.subTest(mode=mode):
                process, _, logs, invocation = self.run_adapter(mode=mode)
                self.assertNotEqual(process.returncode, 0)
                self.assertEqual(process.stdout, "")
                self.assertTrue(invocation.exists())
                self.assertTrue((logs / "cli-events.jsonl").exists())
                self.assertTrue((logs / "cli-stderr.log").exists())
                self.assertTrue((logs / "cli-response.json").exists())
                self.assertTrue(process.stderr.strip())

    def test_model_mismatch_is_rejected_before_cli_invocation(self):
        process, _, logs, invocation = self.run_adapter(packet_model="different-synthetic-model")
        self.assertNotEqual(process.returncode, 0)
        self.assertIn("Configured model mismatch", process.stderr)
        self.assertEqual(process.stdout, "")
        self.assertFalse(invocation.exists())
        self.assertEqual(list(logs.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
