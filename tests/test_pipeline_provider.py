"""Synthetic command-adapter checks; no paid models, network, or benchmark data."""

import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from repair_pipeline.providers import CommandProvider, ProviderError, validate
from repair_pipeline.stage2_differences import schemas


RESPONSE_SCHEMA = {"type": "object", "properties": {"answer": {"type": "string"}},
                   "required": ["answer"], "additionalProperties": False}


class CommandProviderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.number = 0

    def provider(self, code=None, budget=None):
        self.number += 1
        script = self.root / ("adapter_" + str(self.number) + ".py")
        script.write_text(code or (
            "import json,sys\n"
            "packet=json.load(sys.stdin)\n"
            "print(json.dumps({'model':packet['model'], 'usage':{'input_tokens':3,'output_tokens':2},"
            "'cost_usd':0.01,'response':{'answer':'synthetic'}}))\n"))
        config = {"kind": "command", "model": "synthetic-local-adapter-v1",
                  "accounting": "synthetic", "argv": [sys.executable, str(script)]}
        limits = {"max_calls": 4, "max_tokens": 30, "max_input_bytes": 1000000,
                  "max_output_bytes": 100000, "timeout_seconds": 2, **(budget or {})}
        return CommandProvider(config, self.root / ("calls_" + str(self.number)), limits, allow_command=True)

    def envelope(self, **changes):
        value = {"model": "synthetic-local-adapter-v1", "usage": {"input_tokens": 3, "output_tokens": 2},
                 "cost_usd": 0.01, "response": {"answer": "synthetic"}, **changes}
        return "import json,sys\njson.load(sys.stdin)\nprint(" + repr(json.dumps(value)) + ")\n"

    def test_authorization_is_required_before_creating_output(self):
        output = self.root / "unauthorized"
        with self.assertRaises(ProviderError):
            CommandProvider({}, output, {})
        self.assertFalse(output.exists())

    def test_fresh_process_context_and_exact_review_packet(self):
        code = ("import json,os,sys\nfrom pathlib import Path\npacket=json.load(sys.stdin)\n"
                "answer={'pid':os.getpid(),'cwd':os.getcwd(),'prior':Path('state').exists(),"
                "'input':packet['input'],'phase':packet['phase']}\nPath('state').write_text('local')\n"
                "print(json.dumps({'model':packet['model'],'usage':{'input_tokens':3,'output_tokens':2},"
                "'response':answer}))\n")
        provider = self.provider(code)
        schema = {"type": "object"}
        candidate = {"anonymous_candidate": "candidate_hash", "patch": "+modified source"}
        first = provider.request("discover", candidate, schema)
        public = {"issue": "A public contract.", "original_source": "def f(): pass", "test": "run_case"}
        second = provider.request("review", public, schema)
        self.assertNotEqual(first["pid"], second["pid"])
        self.assertNotEqual(first["cwd"], second["cwd"])
        self.assertFalse(first["prior"])
        self.assertFalse(second["prior"])
        self.assertFalse(Path(first["cwd"]).exists())
        self.assertEqual(second["input"], public)
        packet = json.loads((provider.output / "002-review" / "request.json").read_text())
        self.assertEqual(packet["input"], public)
        self.assertNotIn("anonymous_candidate", packet["input"])
        self.assertTrue(packet["fresh_context_required"])
        self.assertEqual(provider.accounting()["reported_tokens"], 10)
        self.assertIsNone(provider.accounting()["reported_cost_usd"])
        self.assertEqual(provider.accounting()["accounting_kind"], "synthetic")

    def test_call_token_and_input_limits_are_recorded_and_enforced(self):
        provider = self.provider(budget={"max_calls": 2})
        self.assertEqual(provider.request("design", {}, RESPONSE_SCHEMA), {"answer": "synthetic"})
        provider.request("review", {}, RESPONSE_SCHEMA)
        with self.assertRaises(ProviderError):
            provider.request("revise", {}, RESPONSE_SCHEMA)
        self.assertEqual(provider.accounting()["calls"], 2)
        self.assertEqual(provider.accounting()["reported_tokens"], 10)
        self.assertAlmostEqual(provider.accounting()["reported_cost_usd"], 0.02)
        metadata = json.loads((provider.output / "001-design" / "metadata.json").read_text())
        self.assertEqual(metadata["status"], "complete")
        self.assertEqual(len(metadata["request_sha256"]), 64)
        provider = self.provider(budget={"max_tokens": 4})
        with self.assertRaisesRegex(ProviderError, "token ceiling"):
            provider.request("discover", {}, RESPONSE_SCHEMA)
        self.assertEqual(provider.accounting()["reported_tokens"], 5)
        with self.assertRaises(ProviderError):
            provider.request("discover", {}, RESPONSE_SCHEMA)
        self.assertEqual(provider.accounting()["calls"], 1)
        provider = self.provider(budget={"max_input_bytes": 1})
        with self.assertRaisesRegex(ProviderError, "Input exceeds"):
            provider.request("discover", {}, RESPONSE_SCHEMA)
        self.assertEqual(provider.accounting()["calls"], 0)
        self.assertEqual(list(provider.output.iterdir()), [])

    def test_schema_rejection_preserves_known_usage(self):
        provider = self.provider(self.envelope(response={"answer": "synthetic", "unexpected": True}))
        with self.assertRaisesRegex(ProviderError, "unknown fields"):
            provider.request("discover", {}, RESPONSE_SCHEMA)
        self.assertEqual(provider.accounting()["reported_tokens"], 5)
        metadata = json.loads((provider.output / "001-discover" / "metadata.json").read_text())
        self.assertEqual(metadata["status"], "error")
        self.assertEqual(metadata["usage"], {"input_tokens": 3, "output_tokens": 2})

    def test_bad_envelopes_model_usage_and_cost_fail_closed(self):
        cases = [self.envelope(model="other-model"), self.envelope(usage={"input_tokens": True, "output_tokens": 2}),
                 self.envelope(usage=None), self.envelope(cost_usd=-1), self.envelope(cost_usd=float("nan")),
                 self.envelope(cost_usd=float("inf")), "import sys\nsys.stdin.read()\nprint('[]')\n"]
        for code in cases:
            with self.subTest(code=code):
                provider = self.provider(code)
                with self.assertRaises(ProviderError):
                    provider.request("discover", {}, RESPONSE_SCHEMA)
                metadata = json.loads((provider.output / "001-discover" / "metadata.json").read_text())
                self.assertEqual(metadata["status"], "error")

    def test_unaccounted_failed_call_disables_followup_and_cost_is_unknown(self):
        provider = self.provider("import sys\nsys.stdin.read()\nprint('invalid json')\n")
        with self.assertRaises(ProviderError):
            provider.request("discover", {}, RESPONSE_SCHEMA)
        self.assertIsNone(provider.accounting()["reported_cost_usd"])
        with self.assertRaises(ProviderError):
            provider.request("discover", {}, RESPONSE_SCHEMA)
        self.assertEqual(provider.accounting()["calls"], 1)

    def test_invalid_cost_and_extra_nonfinite_usage_do_not_become_known_zero(self):
        for changes in ({"cost_usd": -1}, {"usage": {"input_tokens": 3, "output_tokens": 2,
                                                     "extra": float("nan")}}):
            with self.subTest(changes=changes):
                provider = self.provider(self.envelope(**changes))
                with self.assertRaises(ProviderError):
                    provider.request("discover", {}, RESPONSE_SCHEMA)
                self.assertIsNone(provider.accounting()["reported_cost_usd"])
                metadata = json.loads((provider.output / "001-discover" / "metadata.json").read_text())
                self.assertEqual(metadata["status"], "error")

    def test_timeout_includes_adapter_that_never_reads_large_stdin(self):
        provider = self.provider("import time\ntime.sleep(2.5)\n", budget={"timeout_seconds": 1})
        started = time.monotonic()
        with self.assertRaises(ProviderError):
            provider.request("discover", {"large": "x" * 256000}, RESPONSE_SCHEMA)
        self.assertLess(time.monotonic() - started, 2.0)
        metadata = json.loads((provider.output / "001-discover" / "metadata.json").read_text())
        self.assertIn("timeout", metadata["error"])

    def test_stdout_and_stderr_limits_and_nonzero_exit(self):
        for stream in ("stdout", "stderr"):
            provider = self.provider("import sys\nsys.stdin.read()\nsys." + stream + ".write('x'*20000)\n",
                                     budget={"max_output_bytes": 10000})
            with self.subTest(stream=stream), self.assertRaisesRegex(ProviderError, "output ceiling"):
                provider.request("discover", {}, RESPONSE_SCHEMA)
        provider = self.provider("import sys\nsys.stdin.read()\nsys.exit(3)\n")
        with self.assertRaisesRegex(ProviderError, "failed"):
            provider.request("discover", {}, RESPONSE_SCHEMA)

    def test_stage2_schemas_reject_extra_fields_wrong_types_and_nonfinite_json(self):
        review = {"status": "admitted", "reason": "Synthetic public evidence.",
                  "input_supported": True, "expectation_supported": True, "issue_relevant": True,
                  "observation_valid": True, "no_unjustified_implementation_requirement": True,
                  "exception_policy_supported": True, "support": [], "additional_context": []}
        validate(review, schemas.REVIEW)
        for value in ({**review, "hidden_outcomes": []}, {**review, "status": "looks_good"},
                      {**review, "input_supported": 1}):
            with self.subTest(value=value), self.assertRaises(ProviderError):
                validate(value, schemas.REVIEW)
        with self.assertRaises((ValueError, ProviderError)):
            validate({"expected": float("nan")}, {"type": "object"})
        with self.assertRaises(ProviderError):
            validate({"decisions": [{"unit_id": "u"}]}, schemas.DISCOVERY)

    def test_cleanup_permission_error_preserves_primary_failure_and_metadata(self):
        provider = self.provider("import sys\nsys.stdin.read()\nsys.stdout.write('x'*20000)\n",
                                 budget={"max_output_bytes": 10000})
        with patch("repair_pipeline.providers.os.killpg", side_effect=PermissionError("synthetic denied cleanup")):
            with self.assertRaisesRegex(ProviderError, "output ceiling"):
                provider.request("discover", {}, RESPONSE_SCHEMA)
        metadata = json.loads((provider.output / "001-discover/metadata.json").read_text())
        self.assertIn("output ceiling", metadata["error"])
        self.assertIn("synthetic denied cleanup", metadata["cleanup_issues"][0])
        self.assertFalse(provider.accounting()["usage_complete"])
        with self.assertRaisesRegex(ProviderError, "further calls disabled"):
            provider.request("discover", {}, RESPONSE_SCHEMA)

    def test_unconfirmed_cleanup_cannot_return_success(self):
        provider = self.provider()
        with patch("repair_pipeline.providers.os.killpg", side_effect=PermissionError("synthetic denied cleanup")):
            with self.assertRaisesRegex(ProviderError, "cleanup could not be confirmed"):
                provider.request("discover", {}, RESPONSE_SCHEMA)
        metadata = json.loads((provider.output / "001-discover/metadata.json").read_text())
        self.assertEqual(metadata["status"], "error")
        self.assertFalse(provider.accounting()["usage_complete"])


if __name__ == "__main__":
    unittest.main()
