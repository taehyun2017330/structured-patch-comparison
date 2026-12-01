"""Synthetic Stage 2 state-machine tests with fixed responses and mocked execution.

These are engineering checks, not evidence of model judgment or repair quality.
"""

import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from repair_pipeline.providers import ProviderError, validate
from repair_pipeline.stage2_differences import review_packet, run


ISSUE = "value must return its input unchanged."
SOURCE = "def value(item):\n    return item\n"
CITATION = {"source_id": "issue", "quote": ISSUE}
TEST_CODE = "from sample import value\n\ndef run_case():\n    check_call('identity', value)\n"


class FakeProvider:
    """Each response is an explicit fixture; no adapter process or model runs."""

    def __init__(self, steps, max_calls=100):
        self.steps = copy.deepcopy(steps)
        self.max_calls = max_calls
        self.requests = []
        self.attempted_phases = []

    def request(self, phase, payload, schema):
        self.attempted_phases.append(phase)
        if len(self.requests) >= self.max_calls:
            raise ProviderError("Synthetic call budget exhausted")
        if not self.steps:
            raise AssertionError("Unexpected synthetic provider request: " + phase)
        expected_phase, response = self.steps.pop(0)
        if phase != expected_phase:
            raise AssertionError("Expected " + expected_phase + ", received " + phase)
        self.requests.append({"phase": phase, "payload": copy.deepcopy(payload)})
        if isinstance(response, Exception):
            raise response
        response = copy.deepcopy(response)
        validate(response, schema)
        return response

    def accounting(self):
        return {"calls": len(self.requests), "reported_tokens": 0,
                "reported_cost_usd": None, "accounting_kind": "synthetic_fixed_responses"}


class GenerationStateMachineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.base = self.root / "base"
        self.base.mkdir()
        (self.base / "sample.py").write_text(SOURCE)
        (self.base / "details.txt").write_text("The argument is preserved.\n")
        self.outputs = 0
        self.config = {"max_units": 3, "max_processes": 24, "timeout_seconds": 2,
                       "max_context_bytes": 10000, "max_revisions": 1, "repeats": 2}

    def unit(self, uid="unit_a", **changes):
        return {"unit_id": uid, "path": "sample.py", "qualified_name": "value",
                "base": {"source": SOURCE, "start": 1, "end": 2, "witness_lines": [2]},
                "alternatives": {
                    cid: {"source": "def value(item):\n    return item + 1\n", "start": 1, "end": 2,
                          "path": "sample.py", "changed_lines": [2], "witness_lines": [2],
                          "hunks": [{"raw": "TARGET_DIFF_SECRET", "old_start": 1, "new_start": 1}]}
                    for cid in ("c1", "c2")},
                "mapping_status": "mapped", "unresolved": [], **changes}

    def manifest(self, units=None):
        return {"status": "ready", "case_id": "synthetic-generation", "issue": ISSUE,
                "python": sys.executable, "base_checkout": str(self.base),
                "candidates": [{"candidate_id": cid, "checkout": str(self.root / cid),
                                "patch": "SECRET_PATCH_PATH", "sha256": cid * 32} for cid in ("c1", "c2")],
                "inventory": units if units is not None else [self.unit()],
                "public_context": [{"id": "issue", "path": None, "text": ISSUE},
                                   {"id": "source:sample.py", "path": "sample.py", "text": SOURCE}],
                "source_manifest": {"origin": "SOURCE_ORIGIN_SECRET"}}

    def decision(self, uid="unit_a", **changes):
        return {"unit_id": uid, "disposition": "investigate", "relevance": "R1",
                "reason": "The public contract governs the result.",
                "hypothesis": "A changed arithmetic operation may violate identity.",
                "behavioral_contrast": "Returning the input and changing it are distinguishable.",
                "alignment_reason": "Both alternatives retain the original function.",
                "support": [CITATION], "call_path_support": [], **changes}

    def design(self, **changes):
        return {"test_code": TEST_CODE,
                "checks": [{"id": "identity", "args": [3], "kwargs": {}, "expected": 3,
                            "expected_exception": None, "allow_exception_failure": False}],
                "expectation": "The returned value is the same input.",
                "input_rationale": "The public contract allows this integer input.",
                "observation_rationale": "Observe the return of the actual declared function.",
                "support": [CITATION], "witnesses": [{"candidate_id": cid, "lines": [2]}
                                                       for cid in ("c1", "c2")], **changes}

    def review(self, **changes):
        return {"status": "admitted", "reason": "The public identity obligation supports this assertion.",
                "input_supported": True, "expectation_supported": True, "issue_relevant": True,
                "observation_valid": True, "no_unjustified_implementation_requirement": True,
                "exception_policy_supported": True, "support": [CITATION], "additional_context": [], **changes}

    def execution(self, outcomes=None, completed=None):
        outcomes = outcomes or {"base": "pass", "c1": "pass", "c2": "fail"}
        return {"outcomes": outcomes, "completed": "unknown" not in outcomes.values() if completed is None else completed,
                "process_count": 6, "runs": {}, "diagnostics": {}, "synthetic": True}

    def revision(self, source=None):
        return {"test_code": source or TEST_CODE, "diagnosis": "Repair a missing project import.",
                "why_expectation_unchanged": "The body, frozen arguments, and expected result stay identical."}

    def run_stage(self, steps, manifest=None, executions=None, config=None, max_calls=100):
        provider = FakeProvider(steps, max_calls=max_calls)
        self.outputs += 1
        output = self.root / ("generation-" + str(self.outputs))
        results = executions if executions is not None else [self.execution()]
        with patch("repair_pipeline.stage2_differences.execute_test", side_effect=results) as execute:
            summary = run(manifest or self.manifest(), provider, output, {**self.config, **(config or {})})
        self.assertEqual(summary, json.loads((output / "results.json").read_text()))
        return summary, provider, execute, output

    def initial_steps(self, design=None, review=None):
        return [("discover", {"decisions": [self.decision()]}), ("design", design or self.design()),
                ("review", review or self.review())]

    def test_discovery_accounts_for_every_inventory_unit_or_stops_closed(self):
        manifest = self.manifest([self.unit("unit_a"), self.unit("unit_b")])
        for decisions in ([self.decision()], [self.decision(), self.decision()],
                          [self.decision(), self.decision("unknown_unit")]):
            with self.subTest(decisions=decisions):
                summary, provider, execute, output = self.run_stage(
                    [("discover", {"decisions": decisions})], manifest=manifest)
                self.assertEqual(summary["status"], "stopped")
                self.assertIn("every syntactic unit", summary["error"])
                self.assertEqual({unit["unit_id"] for unit in summary["units"]}, {"unit_a", "unit_b"})
                self.assertTrue(all(unit["outcomes"] == {"c1": "unknown", "c2": "unknown"} for unit in summary["units"]))
                self.assertTrue((output / "discovery.json").is_file())
                execute.assert_not_called()
                self.assertEqual(len(provider.requests), 1)

    def test_r3_explicit_abstention_and_unresolved_alignment_never_execute(self):
        manifest = self.manifest([self.unit("unit_a"), self.unit("unit_b", mapping_status="unresolved"), self.unit("unit_c")])
        decisions = [self.decision("unit_a", relevance="R3"), self.decision("unit_b"),
                     self.decision("unit_c", disposition="abstain")]
        summary, provider, execute, output = self.run_stage([("discover", {"decisions": decisions})], manifest=manifest)
        self.assertEqual(len(summary["units"]), 3)
        records = {unit["unit_id"]: unit for unit in summary["units"]}
        self.assertEqual(records["unit_b"]["stop_reason"], "unresolved_alignment")
        self.assertEqual(records["unit_a"]["stop_reason"], "not_supported_for_selection")
        self.assertTrue(all(unit["admission"] == "abstain" for unit in summary["units"]))
        self.assertTrue(all((output / uid / "record.json").is_file() for uid in records))
        self.assertEqual(len(provider.requests), 1)
        execute.assert_not_called()

    def test_invalid_citations_and_review_checklist_cannot_admit(self):
        bad = [{"source_id": "issue", "quote": "Unsupported invented obligation."}]
        cases = [
            [("discover", {"decisions": [self.decision(support=bad)]})],
            [("discover", {"decisions": [self.decision()]}), ("design", self.design(support=bad))],
            self.initial_steps(review=self.review(support=bad)),
            self.initial_steps(review=self.review(expectation_supported=False)),
            self.initial_steps(review=self.review(additional_context=["details.txt"])),
        ]
        for steps in cases:
            with self.subTest(steps=steps):
                summary, _, execute, output = self.run_stage(steps)
                record = summary["units"][0]
                self.assertEqual(summary["status"], "partial")
                self.assertNotEqual(record["admission"], "admitted")
                self.assertEqual(record["stop_reason"], "invalid_or_unavailable_step")
                self.assertEqual(record["outcomes"], {"c1": "unknown", "c2": "unknown"})
                self.assertTrue((output / "unit_a" / "record.json").is_file())
                execute.assert_not_called()

    def test_r1_needs_issue_citation_and_r2_needs_original_call_path_citation(self):
        source_citation = {"source_id": "source:sample.py", "quote": "def value(item):"}
        cases = [self.decision(support=[source_citation]),
                 self.decision(relevance="R2", call_path_support=[CITATION])]
        for decision in cases:
            with self.subTest(decision=decision):
                summary, _, execute, _ = self.run_stage([("discover", {"decisions": [decision]})])
                self.assertEqual(summary["units"][0]["stop_reason"], "invalid_or_unavailable_step")
                execute.assert_not_called()

    def test_review_packet_excludes_candidate_and_discovery_data(self):
        design = {**self.design(), "inventory": "INVENTORY_SECRET", "outcomes": {"c1": "pass"},
                  "candidate_id": "c2", "source_identity": "SOURCE_ORIGIN_SECRET"}
        manifest = self.manifest()
        packet = review_packet(ISSUE, manifest["public_context"], design)
        self.assertEqual(set(packet), {"issue", "sources", "test_code", "checks", "expectation",
                                       "input_rationale", "observation_rationale", "support"})
        summary, provider, execute, _ = self.run_stage(self.initial_steps())
        review_request = next(item["payload"] for item in provider.requests if item["phase"] == "review")
        serialized = json.dumps(review_request)
        for secret in ("TARGET_DIFF_SECRET", "SECRET_PATCH_PATH", "SOURCE_ORIGIN_SECRET", "candidate_id", "outcomes", "hypothesis", "witnesses"):
            self.assertNotIn(secret, serialized)
        self.assertEqual(review_request["sources"], manifest["public_context"])
        self.assertEqual(summary["units"][0]["stop_reason"], "completed_distinguishing")
        execute.assert_called_once()

    def test_context_completion_reads_only_original_source_once(self):
        steps = self.initial_steps(review=self.review(status="needs_context", additional_context=["details.txt"]))
        steps.append(("review", self.review(support=[{"source_id": "source:details.txt", "quote": "The argument is preserved."}])))
        summary, provider, execute, output = self.run_stage(steps)
        reviews = [item["payload"] for item in provider.requests if item["phase"] == "review"]
        self.assertEqual(len(reviews), 2)
        self.assertNotIn("source:details.txt", {item["id"] for item in reviews[0]["sources"]})
        self.assertIn("source:details.txt", {item["id"] for item in reviews[1]["sources"]})
        self.assertTrue((output / "unit_a" / "r0" / "review-packet-completed.json").is_file())
        self.assertTrue(summary["units"][0]["completed"])
        execute.assert_called_once()
        steps = self.initial_steps(review=self.review(status="needs_context", additional_context=["details.txt"]))
        steps.append(("review", self.review(status="needs_context", additional_context=["sample.py"])))
        summary, provider, execute, _ = self.run_stage(steps)
        self.assertEqual(summary["units"][0]["admission"], "abstain")
        self.assertEqual([x["phase"] for x in provider.requests].count("review"), 2)
        execute.assert_not_called()

    def test_context_traversal_is_rejected_without_execution(self):
        summary, provider, execute, _ = self.run_stage(self.initial_steps(
            review=self.review(status="needs_context", additional_context=["../outside.txt"])))
        self.assertIn("unavailable/non-original", summary["units"][0]["error"])
        self.assertEqual([x["phase"] for x in provider.requests].count("review"), 1)
        execute.assert_not_called()

    def test_stable_failure_and_all_pass_are_terminal_without_revision(self):
        cases = [self.execution(), self.execution({"base": "pass", "c1": "pass", "c2": "pass"}),
                 self.execution({"base": "pass", "c1": "fail", "c2": "unknown"})]
        for execution in cases:
            with self.subTest(execution=execution):
                summary, provider, execute, _ = self.run_stage(self.initial_steps(), executions=[execution])
                self.assertNotIn("revise", provider.attempted_phases)
                execute.assert_called_once()
                self.assertEqual(len(summary["units"][0]["attempts"]), 1)
                if not execution["completed"]:
                    self.assertEqual(summary["units"][0]["stop_reason"], "stable_failure_with_unresolved_evidence")
                    self.assertEqual(summary["units"][0]["outcomes"], {"c1": "unknown", "c2": "unknown"})
                    self.assertEqual(summary["units"][0]["attempts"][0]["execution"]["outcomes"]["c1"], "fail")

    def test_unknown_allows_one_import_repair_and_fresh_blinded_review(self):
        initial = self.design(test_code=TEST_CODE.replace("from sample", "from missing_sample"))
        steps = self.initial_steps(design=initial) + [("revise", self.revision()), ("review", self.review())]
        unknown = self.execution({"base": "unknown", "c1": "unknown", "c2": "unknown"})
        summary, provider, execute, output = self.run_stage(steps, executions=[unknown, self.execution()])
        record = summary["units"][0]
        self.assertTrue(record["completed"])
        self.assertEqual(len(record["attempts"]), 2)
        self.assertEqual([x["phase"] for x in provider.requests], ["discover", "design", "review", "revise", "review"])
        self.assertEqual(execute.call_count, 2)
        self.assertEqual(execute.call_args_list[0].kwargs["checks"], execute.call_args_list[1].kwargs["checks"])
        self.assertEqual(execute.call_args_list[0].args[1], execute.call_args_list[1].args[1])
        freezes = [json.loads((output / "unit_a" / ("r" + str(n)) / "freeze.json").read_text()) for n in (0, 1)]
        self.assertEqual(freezes[0]["checks_sha256"], freezes[1]["checks_sha256"])
        self.assertNotEqual(record["attempts"][0]["test_sha256"], record["attempts"][1]["test_sha256"])
        self.assertEqual(summary["process_count"], 12)
        self.assertEqual(summary["process_slots_reserved"], 12)
        reviews = [item["payload"] for item in provider.requests if item["phase"] == "review"]
        self.assertTrue(all("execution" not in packet and "outcomes" not in packet for packet in reviews))

    def test_second_unknown_closes_unit_and_revision_cannot_change_test_body(self):
        unknown = self.execution({"base": "unknown", "c1": "unknown", "c2": "unknown"})
        steps = self.initial_steps() + [("revise", self.revision()), ("review", self.review())]
        summary, provider, execute, _ = self.run_stage(steps, executions=[unknown, unknown])
        self.assertEqual(summary["units"][0]["stop_reason"], "unresolved_revision_limit")
        self.assertEqual([x["phase"] for x in provider.requests].count("revise"), 1)
        self.assertEqual(execute.call_count, 2)
        changed = TEST_CODE.replace("    check_call", "    fixture_input = 4\n    check_call")
        steps = self.initial_steps() + [("revise", self.revision(changed))]
        summary, provider, execute, _ = self.run_stage(steps, executions=[unknown])
        self.assertIn("changed test body/fixture inputs", summary["units"][0]["error"])
        self.assertEqual([x["phase"] for x in provider.requests].count("review"), 1)
        self.assertEqual(summary["units"][0]["outcomes"], {"c1": "unknown", "c2": "unknown"})
        execute.assert_called_once()

    def test_process_slots_remain_reserved_when_execution_raises(self):
        manifest = self.manifest([self.unit("unit_a"), self.unit("unit_b")])
        steps = [("discover", {"decisions": [self.decision("unit_a"), self.decision("unit_b")]}),
                 ("design", self.design()), ("review", self.review()),
                 ("design", self.design()), ("review", self.review())]
        summary, _, execute, output = self.run_stage(steps, manifest=manifest,
            executions=[OSError("Synthetic collector error after starting execution")], config={"max_processes": 6})
        self.assertEqual(summary["process_slots_reserved"], 6)
        self.assertEqual(summary["process_count"], 0)
        self.assertEqual(summary["units"][0]["stop_reason"], "invalid_or_unavailable_step")
        self.assertEqual(summary["units"][1]["stop_reason"], "execution_budget")
        self.assertTrue(all(unit["outcomes"] == {"c1": "unknown", "c2": "unknown"} for unit in summary["units"]))
        self.assertTrue((output / "unit_a" / "r0" / "freeze.json").is_file())
        self.assertTrue((output / "unit_b" / "record.json").is_file())
        execute.assert_called_once()

    def test_provider_budget_exhaustion_closes_unit_and_preserves_records(self):
        summary, provider, execute, output = self.run_stage(self.initial_steps(), max_calls=2)
        self.assertEqual(summary["status"], "partial")
        self.assertEqual(summary["units"][0]["stop_reason"], "invalid_or_unavailable_step")
        self.assertIn("call budget exhausted", summary["units"][0]["error"])
        self.assertEqual(summary["units"][0]["outcomes"], {"c1": "unknown", "c2": "unknown"})
        self.assertEqual(summary["model_accounting"]["calls"], 2)
        self.assertEqual(provider.attempted_phases, ["discover", "design", "review"])
        for relative in ("discovery.json", "unit_a/design.json", "unit_a/targets.json",
                         "unit_a/r0/review-packet.json", "unit_a/record.json", "results.json"):
            self.assertTrue((output / relative).is_file(), relative)
        execute.assert_not_called()

    def test_unit_budget_uses_relevance_priority_and_records_uninvestigated_units(self):
        manifest = self.manifest([self.unit("unit_a"), self.unit("unit_b")])
        source = {"source_id": "source:sample.py", "quote": "def value(item):"}
        decisions = [self.decision("unit_a", relevance="R2", call_path_support=[source]), self.decision("unit_b")]
        steps = [("discover", {"decisions": decisions}), ("design", self.design()), ("review", self.review())]
        summary, provider, execute, _ = self.run_stage(steps, manifest=manifest, config={"max_units": 1})
        self.assertEqual(summary["units"][0]["unit_id"], "unit_b")
        self.assertEqual(summary["units"][1]["stop_reason"], "unit_budget")
        self.assertEqual(next(item for item in provider.requests if item["phase"] == "design")["payload"]["unit"]["unit_id"], "unit_b")
        execute.assert_called_once()


if __name__ == "__main__":
    unittest.main()
