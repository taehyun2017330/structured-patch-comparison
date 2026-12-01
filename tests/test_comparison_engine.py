"""Deterministic engineering checks only: no live model or real-case execution."""
import copy
import json
from pathlib import Path
import tempfile
import sys
import unittest

from repair_comparison.engine import generate, GenerationEngine, InvalidRun, validate_budgets, validate_test
from repair_comparison.selection import derive_selection


def protocol(**overrides):
    return {"model": {"model": "gpt-6-astra", "reasoning_effort": "high"}, "budgets": {
        "max_calls": 8, "max_rounds": 3, "max_tests": 3, "max_properties": 3,
        "max_processes": 60, "process_timeout_seconds": 30, "run_timeout_seconds": 1800,
        "final_repeats": 2, "max_total_tokens": 10000, "max_input_tokens": 6000,
        "max_output_tokens": 3000, "max_reasoning_tokens": 1000,
        "max_context_bytes": 200000, "max_output_bytes": 100000, **overrides}}


def case():
    return {"issue_id": "synthetic-sequence", "candidate_order": ["anonymous-alpha", "anonymous-beta"],
        "order_seed": 123, "public_context": {"issue": "Repeated reads must return the recorded value.",
            "sources": [{"source_id": "original", "path": "store.py",
                         "content": "class Store:\n    def read(self):\n        return None\n"}],
            "existing_tests": ["tests/test_store.py::test_create"]},
        "candidates": [{"candidate_id": "anonymous-alpha", "patch": "candidate secret patch alpha",
                        "source_system": "hidden-system-alpha", "hunks": [{"hunk_id": "hunk1"}]},
                       {"candidate_id": "anonymous-beta", "patch": "candidate secret patch beta",
                        "source_system": "hidden-system-beta", "hunks": [{"hunk_id": "hunk2"}]}]}


def mapped_case():
    inputs = case()
    unit = {"unit_id": "store.py:Store.read", "base": "return None", "mapping_status": "mapped",
            "unresolved": ["Fixture limitation retained verbatim"], "alternatives": {
                "anonymous-alpha": {"source": "return 7"}, "anonymous-beta": {"source": "return 2"}}}
    for number, candidate in enumerate(inputs["candidates"], 1):
        candidate["changed_functions"] = [copy.deepcopy(unit)]
        candidate["hunks"] = [{"hunk_id": f"hunk{number}", "old_path": "store.py", "new_path": "store.py",
            "lines": [{"kind": "-", "old_line": 3, "new_line": None, "text": "        return None"},
                      {"kind": "+", "old_line": None, "new_line": 4,
                       "text": "        return " + ("7" if number == 1 else "2")}]}]
    return inputs


def evidence():
    return [{"source_id": "issue", "start_line": 1, "end_line": 1,
             "quote": "Repeated reads must return the recorded value."}]


def test_source(*, structured=False, revision=False, name="reads"):
    test = {"test_id": name, "scenario_description": "Supported repeated read",
        "source": "from store import Store\ndef test_scenario(observe):\n    s = Store()\n" +
                  ("    s.read()\n" if revision else "") + "    observe('value', s.read())\n",
        "properties": [{"property_id": "value", "requirement": "Recorded value persists",
            "expectation": "Read returns 7", "expected": 7, "evidence": evidence(),
            "observation_description": "Return after supported read sequence",
            "target_ids": ["read"], "requires_success": True}],
        "trace_targets": [{"target_id": "read", "path": "store.py", "symbol": "Store.read", "lines": []}]}
    if structured:
        test["plan_id"] = "plan1"
    return test


def analysis():
    return {"contrasts": [{"contrast_id": "contrast1", "mapped_hunks_and_symbols": ["hunk1", "hunk2"],
        "candidate_alternatives": [{"candidate_id": "anonymous-alpha", "behavior": "A"},
                                   {"candidate_id": "anonymous-beta", "behavior": "B"}],
        "behavioral_difference_type": "state", "issue_or_regression_requirement": "Repeated read",
        "evidence_source_and_span": evidence(), "required_state_or_call_sequence": ["construct", "read twice"],
        "predicted_effect_per_candidate": [{"candidate_id": "anonymous-alpha", "effect": "value"},
                                           {"candidate_id": "anonymous-beta", "effect": "missing"}],
        "proposed_observation": "Second read return", "relevance_status": "supported",
        "unresolved_assumptions": [], "exclusion_or_priority_reason": "Issue support"}],
        "unmapped_hunks": [], "limitations": []}


def planning():
    return {"plans": [{"plan_id": "plan1", "contrast_id": "contrast1", "setup": "Construct a store",
        "actions_and_ordering": ["Read", "Read again"], "observation_point": "Second read",
        "expected_property": "Recorded value persists", "evidence": evidence(),
        "scope_reason": "State reuse is relevant", "dependency_simulation": "None"}], "reason": "Supported"}


class FakeProvider:
    def __init__(self, *, condition="B1", revisions=0, verdict="admit", mutate=None):
        self.condition, self.revisions, self.verdict = condition, revisions, verdict
        self.mutate = mutate
        self.calls = []
        self.generation = 0
        self.accounting_extra = {}

    def request(self, phase, payload, schema):
        self.calls.append(copy.deepcopy({"phase": phase, "payload": payload, "schema": schema}))
        if phase == "analyze":
            response = analysis()
        elif phase == "plan":
            response = planning()
        elif phase == "review":
            response = {"reviews": [{"test_version_id": test["test_version_id"], "verdict": self.verdict,
                "reason": "Synthetic oracle; engineering fixture only", "evidence": evidence(),
                "supported_scenario": True, "relevant_requirement": True, "supported_expectation": True,
                "observation_checks_requirement": True, "implementation_independent": True,
                "property_accounting_complete": True} for test in payload["input"]["tests"]]}
        else:
            self.generation += 1
            if self.generation > self.revisions + 1:
                response = {"decision": "stop", "reason": "No further supported refinement", "tests": [], "suite_changes": []}
            else:
                response = {"decision": "replace", "reason": "Extend supported action sequence",
                    "tests": [test_source(structured=self.condition == "P", revision=self.generation > 1)],
                    "suite_changes": [{"action": "supersede", "test_version_id": test["test_version_id"],
                        "replacement_test_id": "reads", "reason_code": "improved_scenario",
                        "reason": "Preserve the read requirement while extending the supported sequence",
                        "evidence": evidence()} for test in payload["input"].get("active_reviewed_suite", [])]}
        if self.mutate:
            response = self.mutate(phase, response)
        return response

    def accounting(self):
        n = len(self.calls)
        return {"calls": n, "reported_tokens": n * 12, "input_tokens": n * 8,
                "output_tokens": n * 4, "reasoning_tokens": n,
                "reported_cost_usd": None, "accounting_kind": "synthetic", "usage_complete": True,
                **self.accounting_extra}


class ComparisonEngineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.output = self.root / "run"
        self.observed = []

    def executor(self, test, version, repeat, stage):
        self.assertTrue(test["reviewed_at"])
        self.observed.append((test, version, repeat, stage))
        return {"status": "fail" if version == "anonymous-beta" else "pass", "valid": True,
                "reach_verified": True, "observation_verified": True, "supported_expectation": True,
                "process_count": 1, "observations": {"value": 7}}

    def run_engine(self, condition="B1", provider=None, budgets=None, executor=None):
        return generate(case(), protocol(**(budgets or {})), condition, 1,
                        provider if provider is not None else FakeProvider(condition=condition),
                        executor or self.executor, self.output)

    def records(self, name):
        return [json.loads(line) for line in (self.output / name).read_text().splitlines()]

    def test_existing_baseline_makes_no_model_or_process_calls(self):
        result = generate(case(), protocol(), "B0", 1, None, self.executor, self.output)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["calls"], 0)
        self.assertEqual(result["processes"], 0)
        self.assertEqual(result["usage"]["reported_cost_usd"], 0)

    def test_nested_compiler_processes_count_against_same_budget_and_keep_final_repeats(self):
        def nested(test, version, repeat, stage):
            return {**self.executor(test, version, repeat, stage), "process_count": 5}
        result = self.run_engine("B2", FakeProvider(condition="B2", revisions=1),
            budgets={"max_tests": 1, "max_properties": 1, "max_rounds": 2,
                     "max_processes_per_scenario": 5, "max_processes": 45}, executor=nested)
        self.assertEqual(result["status"], "complete", result)
        self.assertEqual(result["processes"], 45)
        rows = self.records("raw_runs.jsonl")
        self.assertEqual(len([row for row in rows if row["stage"] == "probe"]), 3)
        self.assertEqual(len([row for row in rows if row["stage"] == "final"]), 6)
        self.assertTrue(all(row["process_count"] == 5 for row in rows))

    def test_nested_process_reserve_stops_probing_without_losing_final_suite(self):
        def nested(test, version, repeat, stage):
            return {**self.executor(test, version, repeat, stage), "process_count": 5}
        result = self.run_engine("B2", FakeProvider(condition="B2", revisions=1),
            budgets={"max_tests": 1, "max_properties": 1, "max_rounds": 2,
                     "max_processes_per_scenario": 5, "max_processes": 40}, executor=nested)
        self.assertEqual(result["status"], "complete", result)
        self.assertEqual(result["processes"], 30)
        self.assertEqual(len(result["final_tests"]), 1)
        self.assertTrue(all(row["stage"] == "final" for row in self.records("raw_runs.jsonl")))

    def test_nested_process_budget_must_fit_all_final_repetitions(self):
        with self.assertRaises(InvalidRun):
            validate_budgets(protocol(max_tests=1, max_properties=1,
                max_processes_per_scenario=5, max_processes=29))

    def test_b1_never_receives_candidate_context_or_candidate_feedback(self):
        provider = FakeProvider(revisions=1)
        result = self.run_engine(provider=provider)
        self.assertEqual(result["status"], "complete", result)
        for call in provider.calls:
            text = json.dumps(call)
            for forbidden in ("candidate secret patch", "hidden-system", "anonymous-alpha", "anonymous-beta"):
                self.assertNotIn(forbidden, text)
        self.assertEqual(len(result["final_tests"]), 1)
        for execution in self.records("raw_runs.jsonl"):
            if execution["candidate_id"] != "original":
                self.assertEqual(execution["stage"], "final")
                self.assertLessEqual(result["final_suite_frozen_at"], execution["started_at"])

    def test_refinement_feedback_preserves_mapping_and_exception_evidence_compactly(self):
        def execute(test, version, repeat, stage):
            return {**self.executor(test, version, repeat, stage),
                "kind": "required_success_violation", "function_call_counts": {"read": 1},
                "function_targets_reached": ["read"], "operation_targets_reached": ["read"],
                "all_targets_reached": True, "all_properties_observed": True,
                "target_mappings": [{"target_id": "read", "path": "store.py", "symbol": "Store.read",
                    "original_lines": [3], "resolved_lines": [4], "mapping_status": "mapped",
                    "function_span": [2, 4], "source_path": "/private/probe/source/store.py",
                    "source_sha256": "omitted-source-hash", "statement_mappings": [
                        {"method": "unique_ast_identity", "original_ast_sha256": "omitted-ast-hash"}]}],
                "exception_attribution": {"eligible_exception_class": True, "target_ids": ["read"],
                    "required_success_properties": ["value"], "policy": "long constant worker policy",
                    "bindings": [{"target_id": "read", "path": "store.py", "line": 4,
                        "mapping_status": "mapped", "project_frames_only_after_target": True}]}}
        provider = FakeProvider(condition="B2", revisions=1)
        result = self.run_engine("B2", provider, executor=execute)
        self.assertEqual(result["status"], "complete", result)
        feedback = next(c for c in provider.calls if c["phase"] == "refine")["payload"]["input"]["execution_feedback"]
        self.assertEqual(len(feedback), 3)
        for row in feedback:
            self.assertEqual(row["function_call_counts"], {"read": 1})
            self.assertEqual(row["function_targets_reached"], ["read"])
            self.assertEqual(row["operation_targets_reached"], ["read"])
            self.assertTrue(row["all_targets_reached"])
            self.assertTrue(row["all_properties_observed"])
            self.assertEqual(row["kind"], "required_success_violation")
            self.assertEqual(row["target_mappings"][0]["resolved_lines"], [4])
            self.assertEqual(row["target_mappings"][0]["mapping_methods"], ["unique_ast_identity"])
            self.assertNotIn("source_path", row["target_mappings"][0])
            self.assertNotIn("source_sha256", row["target_mappings"][0])
            self.assertEqual(row["exception_attribution"]["required_success_properties"], ["value"])
            self.assertTrue(row["exception_attribution"]["bindings"][0]["project_frames_only_after_target"])
        # Exercise the filter directly against mixed records: new nested evidence
        # must not become a second route for candidate-only results into B1.
        blind = object.__new__(GenerationEngine)
        blind.condition = "B1"
        blinded = blind._feedback(self.records("raw_runs.jsonl"))
        self.assertTrue(blinded)
        self.assertEqual({row["candidate_id"] for row in blinded}, {"original"})

    def test_b2_has_candidate_context_without_structured_inputs_or_plans(self):
        provider = FakeProvider(condition="B2")
        result = self.run_engine("B2", provider)
        self.assertEqual(result["status"], "complete", result)
        generation = next(c for c in provider.calls if c["phase"] == "generate")
        self.assertIn("candidates", generation["payload"]["input"])
        self.assertNotIn("contrasts", generation["payload"]["input"])
        self.assertNotIn("plans", generation["payload"]["input"])
        self.assertNotIn("plan_id", json.dumps(generation["schema"]))
        self.assertEqual(result["contrasts"], 0)
        self.assertEqual(result["plans"], 0)
        self.assertNotIn("hidden-system", json.dumps(provider.calls))

    def test_candidate_presentation_follows_shared_frozen_order(self):
        inputs = case()
        inputs["candidate_order"].reverse()
        provider = FakeProvider(condition="B2")
        result = generate(inputs, protocol(), "B2", 1, provider, self.executor, self.output)
        self.assertEqual(result["status"], "complete", result)
        call = next(c for c in provider.calls if c["phase"] == "generate")
        self.assertEqual([c["candidate_id"] for c in call["payload"]["input"]["candidates"]],
                         inputs["candidate_order"])

    def test_p_uses_eight_total_calls_for_three_reviewed_semantic_rounds(self):
        provider = FakeProvider(condition="P", revisions=2)
        result = self.run_engine("P", provider)
        self.assertEqual(result["status"], "complete", result)
        self.assertEqual([c["phase"] for c in provider.calls],
                         ["analyze", "plan", "generate", "review", "refine", "review", "refine", "review"])
        self.assertEqual(result["calls"], 8)
        self.assertEqual(result["rounds"], 3)
        self.assertEqual(result["total_versions"], 3)
        self.assertEqual(result["processes"], 12)
        self.assertEqual(result["final_tests"][0]["contrast_id"], "contrast1")
        versions = self.records("test_versions.jsonl")
        self.assertNotEqual(versions[0]["source_sha256"], versions[1]["source_sha256"])
        self.assertEqual(versions[1]["parent_version_id"], versions[0]["version_id"])
        for review in [c for c in provider.calls if c["phase"] == "review"]:
            serialized = json.dumps(review["payload"]["input"])
            for absent in ("candidate secret", "anonymous-alpha", "anonymous-beta", "execution_feedback", "contrasts", "plans"):
                self.assertNotIn(absent, serialized)
        for execution in self.records("raw_runs.jsonl"):
            review = next(r for r in self.records("reviews.jsonl") if r["review_id"] == execution["review_id"])
            self.assertEqual(review["test_sha256"], execution["test_sha256"])
            self.assertLessEqual(review["frozen_at"], execution["started_at"])

    def test_process_budget_reserves_final_fresh_repetitions(self):
        provider = FakeProvider(condition="P", revisions=2)
        result = self.run_engine("P", provider, {"max_processes": 18})
        self.assertEqual(result["status"], "complete", result)
        self.assertEqual(result["rounds"], 1)
        self.assertEqual(result["processes"], 6)
        self.assertTrue(any("reserve" in stop for stop in result["stop_reasons"]))
        self.assertEqual({r["stage"] for r in self.records("raw_runs.jsonl")}, {"final"})

    def test_omitted_discriminator_is_retained_repeated_and_used_for_selection(self):
        def mutate(phase, response):
            if phase == "refine" and response["tests"]:
                response["tests"][0]["test_id"] = "other"
                response["suite_changes"] = []
            return response
        def execute(test, version, repeat, stage):
            result = self.executor(test, version, repeat, stage)
            if test["test_id"] == "other":
                result["status"] = "pass"
            return result
        provider = FakeProvider(condition="B2", revisions=1, mutate=mutate)
        result = self.run_engine("B2", provider, executor=execute)
        self.assertEqual(result["status"], "complete", result)
        self.assertEqual([t["test_id"] for t in result["final_tests"]], ["reads", "other"])
        rows = self.records("raw_runs.jsonl")
        first = result["final_tests"][0]
        retained = [r for r in rows if r["test_version_id"] == first["test_version_id"] and r["stage"] == "final"]
        self.assertEqual(len(retained), 6)
        self.assertEqual({(r["candidate_id"], r["repeat"]) for r in retained},
                         {(c, repeat) for c in ("original", *case()["candidate_order"]) for repeat in (1, 2)})
        selection = derive_selection(case()["candidate_order"], result["final_tests"], self.records("reviews.jsonl"),
                                     rows, run_id=result["run_id"], condition="B2", run_status=result["status"])
        self.assertEqual(selection["status"], "unique_survivor")
        self.assertEqual(selection["selected_candidate"], "anonymous-alpha")
        self.assertEqual(selection["rejected"], {"anonymous-beta": [first["test_version_id"]]})
        updates = [r for r in self.records("events.jsonl") if r["record_type"] == "suite_update"]
        self.assertIn(first["test_version_id"], updates[-1]["retained_test_version_ids"])
        self.assertLessEqual(result["processes"], result["budgets"]["max_processes"])

    def test_explicit_supersession_is_review_bound_and_audited(self):
        result = self.run_engine("B2", FakeProvider(condition="B2", revisions=1))
        self.assertEqual(result["status"], "complete", result)
        versions = self.records("test_versions.jsonl")
        change = self.records("suite_changes.jsonl")[0]
        self.assertTrue(change["applied"])
        self.assertEqual(change["test_version_id"], versions[0]["test_version_id"])
        self.assertEqual(change["replacement_test_version_id"], versions[1]["test_version_id"])
        self.assertEqual(change["replacement_review_id"], result["final_tests"][0]["review_id"])
        self.assertTrue(change["reason"])
        self.assertEqual(len(change["prior_probe_execution_ids"]), 3)
        self.assertEqual([t["test_version_id"] for t in result["final_tests"]], [versions[1]["test_version_id"]])

    def test_rejected_replacement_keeps_prior_reviewed_version(self):
        def mutate(phase, response):
            if phase == "review":
                for review in response["reviews"]:
                    if review["test_version_id"].endswith(".v2"):
                        review["verdict"] = "reject"
            return response
        result = self.run_engine("B2", FakeProvider(condition="B2", revisions=1, mutate=mutate))
        self.assertEqual(result["status"], "complete", result)
        self.assertEqual(len(result["final_tests"]), 1)
        self.assertTrue(result["final_tests"][0]["test_version_id"].endswith(".v1"))
        change = self.records("suite_changes.jsonl")[0]
        self.assertFalse(change["applied"])
        self.assertEqual(change["application_reason"], "replacement_not_admitted_prior_test_retained")
        self.assertEqual(len([r for r in self.records("raw_runs.jsonl") if r["stage"] == "final"]), 6)

    def test_capacity_conflict_keeps_prior_suite_and_finishes_within_budget(self):
        def mutate(phase, response):
            if phase == "refine" and response["tests"]:
                response["tests"][0]["test_id"] = "other"
                response["suite_changes"] = []
            return response
        result = self.run_engine("B2", FakeProvider(condition="B2", revisions=2, mutate=mutate),
                                 {"max_tests": 1, "max_properties": 1, "max_processes": 12})
        self.assertEqual(result["status"], "complete", result)
        self.assertEqual([t["test_id"] for t in result["final_tests"]], ["reads"])
        self.assertEqual(result["processes"], 9)
        self.assertEqual(result["calls"], 4)
        self.assertTrue(any("suite budget" in reason for reason in result["stop_reasons"]))
        updates = [r for r in self.records("events.jsonl") if r["record_type"] == "suite_update"]
        self.assertFalse(updates[-1]["applied"])

    def test_empty_refinement_does_not_erase_prior_suite(self):
        def mutate(phase, response):
            if phase == "refine":
                response.update({"decision": "update", "tests": [], "suite_changes": []})
            return response
        result = self.run_engine("B2", FakeProvider(condition="B2", revisions=1, mutate=mutate))
        self.assertEqual(result["status"], "complete", result)
        self.assertEqual(len(result["final_tests"]), 1)
        self.assertTrue(result["final_tests"][0]["test_version_id"].endswith(".v1"))
        self.assertEqual(result["processes"], 9)

    def test_removal_requires_exact_active_version_and_records_reason(self):
        def mutate(phase, response):
            if phase == "refine" and response["tests"]:
                response["tests"] = []
                change = response["suite_changes"][0]
                change.update({"action": "remove", "replacement_test_id": None,
                    "reason_code": "unsupported_expectation", "reason": "Independent contract review no longer supports this oracle"})
            return response
        result = self.run_engine("B2", FakeProvider(condition="B2", revisions=1, mutate=mutate))
        self.assertEqual(result["status"], "complete", result)
        self.assertEqual(result["final_tests"], [])
        change = self.records("suite_changes.jsonl")[0]
        self.assertTrue(change["applied"])
        self.assertEqual(change["action"], "remove")
        self.assertTrue(change["reason"])
        self.assertEqual(len(change["prior_probe_execution_ids"]), 3)

    def test_implicit_same_id_revision_cannot_silently_replace_prior_version(self):
        def mutate(phase, response):
            if phase in ("generate", "refine"):
                response["suite_changes"] = []
            return response
        result = self.run_engine("B2", FakeProvider(condition="B2", revisions=1, mutate=mutate))
        self.assertEqual(result["status"], "complete", result)
        self.assertEqual([t["test_version_id"].split(".")[-1] for t in result["final_tests"]], ["v1", "v2"])
        self.assertEqual(len([r for r in self.records("raw_runs.jsonl") if r["stage"] == "final"]), 12)

    def test_stale_or_missing_supersession_target_is_rejected_without_retiring_test(self):
        def mutate(phase, response):
            if phase == "refine" and response["tests"]:
                response["suite_changes"][0]["test_version_id"] = "absent.v1"
            return response
        result = self.run_engine("B2", FakeProvider(condition="B2", revisions=1, mutate=mutate))
        self.assertEqual(result["status"], "invalid", result)
        self.assertIn("active reviewed test version", result["invalid_run_reasons"][0])
        self.assertEqual(len(result["final_tests"]), 1)
        self.assertTrue(result["final_tests"][0]["test_version_id"].endswith(".v1"))

    def test_rejected_tests_are_preserved_but_not_executed(self):
        result = self.run_engine(provider=FakeProvider(verdict="reject"))
        self.assertEqual(result["status"], "complete", result)
        self.assertTrue(result["no_valid_tests"])
        self.assertEqual(result["processes"], 0)
        self.assertEqual(len(self.records("test_versions.jsonl")), 1)
        self.assertEqual(self.records("reviews.jsonl")[0]["verdict"], "reject")

    def test_unknown_execution_evidence_never_becomes_failure(self):
        def executor(*args):
            return {"status": "fail", "valid": True, "reach_verified": False,
                    "observation_verified": False, "supported_expectation": True}
        result = self.run_engine(executor=executor)
        self.assertEqual(result["status"], "complete", result)
        self.assertEqual({r["status"] for r in self.records("raw_runs.jsonl")}, {"unknown"})
        self.assertEqual({r["reported_status"] for r in self.records("raw_runs.jsonl")}, {"fail"})

    def test_executor_exception_is_unknown_with_evidence_record(self):
        def executor(*args):
            raise RuntimeError("synthetic environment failure")
        result = self.run_engine(executor=executor)
        self.assertEqual(result["status"], "complete", result)
        self.assertEqual({r["status"] for r in self.records("raw_runs.jsonl")}, {"unknown"})
        self.assertIn("environment failure", self.records("raw_runs.jsonl")[0]["error"])

    def test_token_overrun_and_missing_usage_invalidate_without_final_execution(self):
        provider = FakeProvider()
        result = self.run_engine(provider=provider, budgets={"max_total_tokens": 10})
        self.assertEqual(result["status"], "invalid")
        self.assertEqual(result["processes"], 0)
        self.assertIn("token ceiling", result["invalid_run_reasons"][0])
        self.assertTrue((self.output / "prompts_and_model_settings/01-generate/response.json").exists())

    def test_reported_per_call_context_token_ceiling_invalidates(self):
        result = self.run_engine(budgets={"max_context_tokens": 7})
        self.assertEqual(result["status"], "invalid")
        self.assertEqual(result["processes"], 0)
        self.assertIn("context-token", result["invalid_run_reasons"][0])

    def test_failed_provider_retains_exact_request_error_and_incomplete_usage(self):
        class FailedProvider(FakeProvider):
            def request(self, phase, payload, schema):
                self.calls.append({"phase": phase})
                self.accounting_extra = {"usage_complete": False}
                raise RuntimeError("synthetic provider failure")
        result = self.run_engine(provider=FailedProvider())
        self.assertEqual(result["status"], "invalid")
        self.assertTrue((self.output / "run.json").is_file())
        self.assertIn("synthetic provider failure", self.records("model_calls.jsonl")[0]["error"])
        self.assertFalse(self.records("usage.jsonl")[0]["cumulative"]["usage_complete"])
        self.assertIsNone(self.records("model_calls.jsonl")[0]["response_path"])

    def test_interrupted_provider_retains_incomplete_run(self):
        class InterruptedProvider(FakeProvider):
            def request(self, phase, payload, schema):
                self.calls.append({"phase": phase})
                raise KeyboardInterrupt("synthetic interruption")
        result = self.run_engine(provider=InterruptedProvider())
        self.assertEqual(result["status"], "invalid")
        self.assertIn("KeyboardInterrupt", result["invalid_run_reasons"][0])
        self.assertTrue((self.output / "run.json").is_file())

    def test_real_worker_interface_reaches_sequence_and_records_distinction(self):
        from repair_comparison.execution import ScenarioExecutor
        checkouts = {}
        for version, value in (("original", 7), ("anonymous-alpha", 7), ("anonymous-beta", 2)):
            checkout = self.root / version
            checkout.mkdir()
            (checkout / "store.py").write_text("class Store:\n    def read(self):\n        return " + str(value) + "\n")
            checkouts[version] = checkout
        executor = ScenarioExecutor(checkouts, sys.executable, self.root / "processes",
                                    engineering_native=True, max_processes=12)
        provider = FakeProvider(condition="P", revisions=2)
        result = self.run_engine("P", provider, executor=executor)
        self.assertEqual(result["status"], "complete", result)
        rows = self.records("raw_runs.jsonl")
        self.assertEqual(len(rows), 12)
        self.assertEqual(len({r["process_id"] for r in rows}), 12)
        self.assertEqual({r["status"] for r in rows if r["candidate_id"] == "anonymous-beta"}, {"fail"})
        self.assertEqual({r["status"] for r in rows if r["candidate_id"] != "anonymous-beta"}, {"pass"})
        self.assertTrue(all(r["source_before"] == r["source_after"] for r in rows))
        refinement = [c for c in provider.calls if c["phase"] == "refine"][-1]
        feedback = refinement["payload"]["input"]["execution_feedback"]
        self.assertTrue(all(r["operation_counts"]["read"] == 2 for r in feedback))
        self.assertTrue(all(r["trace"] for r in feedback))

    def test_worker_missing_observation_is_unknown_for_original_and_candidates(self):
        from repair_comparison.execution import ScenarioExecutor
        checkouts = {}
        for version in ("original", "anonymous-alpha", "anonymous-beta"):
            checkout = self.root / version
            checkout.mkdir()
            (checkout / "store.py").write_text("class Store:\n    def read(self):\n        return 7\n")
            checkouts[version] = checkout
        def mutate(phase, response):
            if phase == "generate":
                response["tests"][0]["source"] = "from store import Store\ndef test_scenario(observe):\n    Store().read()\n"
            return response
        executor = ScenarioExecutor(checkouts, sys.executable, self.root / "processes", engineering_native=True)
        result = self.run_engine(provider=FakeProvider(mutate=mutate), executor=executor)
        self.assertEqual(result["status"], "complete", result)
        rows = self.records("raw_runs.jsonl")
        self.assertEqual({r["status"] for r in rows}, {"unknown"})
        self.assertTrue(all(r["reach_verified"] for r in rows))
        self.assertFalse(any(r["observation_verified"] for r in rows))
        self.assertTrue(result["no_valid_tests"])
        self.assertFalse(result["no_admitted_tests"])

    def test_live_provider_without_verified_read_isolation_is_blocked_before_call(self):
        provider = FakeProvider()
        provider.accounting_extra = {"accounting_kind": "provider_reported", "model": "gpt-6-astra",
                                     "reasoning_effort": "high", "isolation_verified": False}
        result = self.run_engine(provider=provider)
        self.assertEqual(result["status"], "invalid")
        self.assertEqual(len(provider.calls), 0)
        self.assertIn("isolation", result["invalid_run_reasons"][0])

    def test_explicit_string_model_protocol_reaches_real_accounting_stub(self):
        # Exercise the live-accounting path without invoking any model service.
        provider = FakeProvider()
        provider.accounting_extra = {"accounting_kind": "provider_reported", "model": "gpt-6-astra",
                                     "reasoning_effort": "high", "isolation_verified": True}
        config = {**protocol(), "model": "gpt-6-astra", "reasoning_effort": "high"}
        result = generate(case(), config, "B1", 1, provider, self.executor, self.output)
        self.assertEqual(result["status"], "complete", result)
        self.assertEqual(provider.calls[0]["phase"], "generate")
        self.assertEqual(result["calls"], 3)

    def test_explicit_model_configuration_mismatch_or_missing_setting_blocks_call(self):
        cases = [({**protocol(), "model": "gpt-6-astra", "reasoning_effort": "high"},
                  {"model": "different-model"}, "differs from requested model"),
                 ({**protocol(), "model": "gpt-6-astra"}, {}, "explicitly specify"),
                 ({**protocol(), "reasoning_effort": "low"}, {}, "Conflicting requested reasoning"),
                 ({**protocol(), "model": "gpt-6-astra", "reasoning_effort": "high"},
                  {"reasoning_effort": "low"}, "differs from requested setting")]
        for number, (config, changes, message) in enumerate(cases):
            with self.subTest(number=number):
                provider = FakeProvider()
                provider.accounting_extra = {"accounting_kind": "provider_reported", "model": "gpt-6-astra",
                    "reasoning_effort": "high", "isolation_verified": True, **changes}
                result = generate(case(), config, "B1", 1, provider, self.executor, self.root / f"case-{number}")
                self.assertEqual(result["status"], "invalid", result)
                self.assertEqual(provider.calls, [])
                self.assertIn(message, result["invalid_run_reasons"][0])

    def test_candidate_identity_in_test_is_not_forwarded_to_reviewer(self):
        def mutate(phase, response):
            if phase == "generate":
                response["tests"][0]["scenario_description"] += " anonymous-alpha"
            return response
        provider = FakeProvider(mutate=mutate)
        result = self.run_engine(provider=provider)
        self.assertEqual(result["status"], "invalid")
        self.assertEqual([c["phase"] for c in provider.calls], ["generate"])
        self.assertIn("identity leaked", result["invalid_run_reasons"][0])

    def test_evidence_span_mismatch_prevents_review_and_execution(self):
        def mutate(phase, response):
            if phase == "generate":
                response["tests"][0]["properties"][0]["evidence"][0]["quote"] = "invented requirement"
            return response
        result = self.run_engine(provider=FakeProvider(mutate=mutate))
        self.assertEqual(result["status"], "invalid")
        self.assertEqual(result["calls"], 1)
        self.assertEqual(result["processes"], 0)

    def test_unique_verbatim_quote_with_wrong_span_is_resolved_and_logged(self):
        quote = "return None"
        def mutate(phase, response):
            citation = {"source_id": "original", "start_line": 1, "end_line": 1, "quote": quote}
            if phase == "generate":
                response["tests"][0]["properties"][0]["evidence"] = [citation]
            elif phase == "review":
                response["reviews"][0]["evidence"] = [citation]
            return response
        provider = FakeProvider(mutate=mutate)
        result = self.run_engine(provider=provider)
        self.assertEqual(result["status"], "complete", result)
        self.assertEqual([c["phase"] for c in provider.calls], ["generate", "review", "refine"])
        resolutions = self.records("citation_resolutions.jsonl")
        self.assertEqual(len(resolutions), 2)
        for row in resolutions:
            self.assertEqual(row["requested_span"], {"start_line": 1, "end_line": 1})
            self.assertEqual(row["resolved_span"], {"start_line": 3, "end_line": 3})
            self.assertEqual(row["quote"], quote)
            self.assertEqual(row["source_id"], "original")
            self.assertEqual(row["quote_occurrences"], 1)
            self.assertEqual(len(row["source_sha256"]), 64)
            self.assertFalse(row["semantic_approval"])
        self.assertEqual(result["citation_resolution_ids"], [row["id"] for row in resolutions])
        final_citation = result["final_tests"][0]["properties"][0]["evidence"][0]
        self.assertEqual(final_citation, {"source_id": "original", "start_line": 3, "end_line": 3, "quote": quote})
        raw = json.loads((self.output / "prompts_and_model_settings/01-generate/response.json").read_text())
        self.assertEqual(raw["tests"][0]["properties"][0]["evidence"][0]["start_line"], 1)
        self.assertEqual(raw["tests"][0]["properties"][0]["evidence"][0]["quote"], quote)
        raw_review = json.loads((self.output / "prompts_and_model_settings/02-review/response.json").read_text())
        self.assertEqual(raw_review["reviews"][0]["evidence"][0]["start_line"], 1)

    def test_ambiguous_missing_or_unavailable_source_citation_is_not_repaired(self):
        situations = [("original", "return None", "ambiguous"),
                      ("original", "missing exact quotation", "does not match"),
                      ("evaluator_only", "return None", "Unresolvable evidence source")]
        for number, (source_id, quote, reason) in enumerate(situations):
            with self.subTest(reason=reason):
                inputs = case()
                inputs["public_context"]["sources"][0]["content"] += "def unrelated():\n    return None\n"
                def mutate(phase, response):
                    if phase == "generate":
                        response["tests"][0]["properties"][0]["evidence"] = [{"source_id": source_id,
                            "start_line": 1, "end_line": 1, "quote": quote}]
                    return response
                output = self.root / f"citation-{number}"
                provider = FakeProvider(mutate=mutate)
                result = generate(inputs, protocol(), "B1", 1, provider, self.executor, output)
                self.assertEqual(result["status"], "invalid", result)
                self.assertIn(reason, result["invalid_run_reasons"][0])
                self.assertEqual([c["phase"] for c in provider.calls], ["generate"])
                self.assertEqual((output / "citation_resolutions.jsonl").read_text(), "")

    def test_all_model_roles_get_same_numbered_public_context_with_raw_inputs_preserved(self):
        expected = {"issue": "1: Repeated reads must return the recorded value.",
                    "content": "1: class Store:\n2:     def read(self):\n3:         return None"}
        for condition in ("B1", "B2", "P"):
            with self.subTest(condition=condition):
                inputs = case()
                provider = FakeProvider(condition=condition)
                output = self.root / f"numbered-{condition}"
                result = generate(inputs, protocol(), condition, 1, provider, self.executor, output)
                self.assertEqual(result["status"], "complete", result)
                contexts = [call["payload"]["input"]["public_context"] for call in provider.calls]
                self.assertTrue(contexts)
                self.assertTrue(all(context == contexts[0] for context in contexts))
                for context in contexts:
                    self.assertEqual(context["issue"], expected["issue"])
                    self.assertEqual(context["sources"][0]["content"], expected["content"])
                    self.assertEqual(set(context["sources"][0]), {"source_id", "path", "content"})
                    self.assertEqual(len(context["sources"]), 1)
                    self.assertNotIn("hidden-system", json.dumps(context))
                    self.assertNotIn("candidate secret", json.dumps(context))
                saved = json.loads((output / "inputs.json").read_text())
                self.assertEqual(saved["public_context"], inputs["public_context"])

    def test_analyzer_may_cite_supplied_candidate_hunks_with_original_file_line_numbers(self):
        def mutate(phase, response):
            if phase == "analyze":
                response["contrasts"][0]["evidence_source_and_span"] += [
                    {"source_id": "hunk1", "start_line": 4, "end_line": 4, "quote": "return 7"},
                    {"source_id": "hunk2:old", "start_line": 3, "end_line": 3, "quote": "return None"},
                    {"source_id": "hunk2", "start_line": 1, "end_line": 1, "quote": "return 2"}]
            return response
        provider = FakeProvider(condition="P", mutate=mutate)
        result = generate(mapped_case(), protocol(), "P", 1, provider, self.executor, self.output)
        self.assertEqual(result["status"], "complete", result)
        analyze = next(c for c in provider.calls if c["phase"] == "analyze")["payload"]["input"]
        registry = {source["source_id"]: source for source in analyze["candidate_evidence_sources"]}
        self.assertEqual(registry["hunk1"]["content"], "4:         return 7")
        self.assertEqual(registry["hunk2:old"]["content"], "3:         return None")
        self.assertIn("never correctness", analyze["candidate_evidence_policy"])
        for call in provider.calls:
            if call["phase"] != "analyze":
                self.assertNotIn("candidate_evidence_sources", call["payload"]["input"])
        resolutions = self.records("citation_resolutions.jsonl")
        self.assertEqual(len(resolutions), 1)
        self.assertEqual(resolutions[0]["source_id"], "hunk2")
        self.assertEqual(resolutions[0]["resolved_span"], {"start_line": 4, "end_line": 4})
        self.assertEqual(resolutions[0]["source_scope"], "candidate_hunk_analysis_only")
        self.assertEqual(self.records("contrasts.jsonl")[0]["mapped_hunks_and_symbols"], ["hunk1", "hunk2"])

    def test_candidate_evidence_cannot_support_plan_property_or_blind_review_expectations(self):
        for phase_to_change in ("plan", "generate", "review"):
            with self.subTest(phase=phase_to_change):
                def mutate(phase, response):
                    evidence = [{"source_id": "hunk1", "start_line": 4, "end_line": 4, "quote": "return 7"}]
                    if phase == phase_to_change:
                        if phase == "plan":
                            response["plans"][0]["evidence"] = evidence
                        elif phase == "generate":
                            response["tests"][0]["properties"][0]["evidence"] = evidence
                        else:
                            response["reviews"][0]["evidence"] = evidence
                    return response
                provider = FakeProvider(condition="P", mutate=mutate)
                result = generate(mapped_case(), protocol(), "P", 1, provider, self.executor,
                                  self.root / ("forbidden-citation-" + phase_to_change))
                self.assertEqual(result["status"], "invalid", result)
                self.assertIn("Unresolvable evidence source", result["invalid_run_reasons"][0])
                self.assertEqual(result["processes"], 0)

    def test_shared_candidate_unit_projection_is_lossless_and_b1_has_no_registry(self):
        inputs = mapped_case()
        for condition in ("B1", "B2"):
            with self.subTest(condition=condition):
                provider = FakeProvider(condition=condition)
                output = self.root / ("unit-projection-" + condition)
                result = generate(inputs, protocol(), condition, 1, provider, self.executor, output)
                self.assertEqual(result["status"], "complete", result)
                projection = json.loads((output / "context_projection.json").read_text())
                self.assertTrue(projection["reconstruction_verified"])
                self.assertEqual(projection["unit_reference_count"], 2)
                self.assertEqual(projection["shared_unit_count"], 1)
                self.assertEqual(projection["preserved_hunk_ids"], ["hunk1", "hunk2"])
                self.assertEqual(projection["analysis_evidence_sources"], [])
                generation = provider.calls[0]["payload"]["input"]
                if condition == "B1":
                    for call in provider.calls:
                        for field in ("candidates", "shared_changed_functions", "candidate_evidence_sources"):
                            self.assertNotIn(field, call["payload"]["input"])
                    self.assertNotIn("candidate secret", json.dumps(provider.calls))
                else:
                    self.assertEqual(len(generation["shared_changed_functions"]), 1)
                    unit = generation["shared_changed_functions"][0]
                    self.assertEqual(unit["unit"], inputs["candidates"][0]["changed_functions"][0])
                    for original, candidate in zip(inputs["candidates"], generation["candidates"]):
                        self.assertEqual(candidate["hunks"], original["hunks"])
                        self.assertEqual(candidate["patch"], original["patch"])
                        self.assertEqual(candidate["changed_function_refs"], [{"projection_id": unit["projection_id"]}])

    def test_distinct_same_id_units_are_preserved_as_separate_variants(self):
        inputs = mapped_case()
        inputs["candidates"][1]["changed_functions"][0]["unresolved"].append("Different supplied metadata")
        provider = FakeProvider(condition="B2")
        result = generate(inputs, protocol(), "B2", 1, provider, self.executor, self.output)
        self.assertEqual(result["status"], "complete", result)
        shared = provider.calls[0]["payload"]["input"]["shared_changed_functions"]
        self.assertEqual(len(shared), 2)
        self.assertNotEqual(shared[0]["projection_id"], shared[1]["projection_id"])
        self.assertEqual([row["unit"] for row in shared], [c["changed_functions"][0] for c in inputs["candidates"]])

    def test_hunk_omission_invalidates_structured_analysis(self):
        def mutate(phase, response):
            if phase == "analyze":
                response["contrasts"][0]["mapped_hunks_and_symbols"] = ["hunk1"]
            return response
        result = self.run_engine("P", FakeProvider(condition="P", mutate=mutate))
        self.assertEqual(result["status"], "invalid")
        self.assertIn("omitted", result["invalid_run_reasons"][0])

    def test_analysis_wire_schema_enumerates_exact_hunks_without_mutating_shared_schema(self):
        from repair_comparison import schemas
        from repair_comparison.wire import strict_schema
        original_schema = copy.deepcopy(schemas.ANALYSIS)
        provider = FakeProvider(condition="P")
        result = self.run_engine("P", provider)
        self.assertEqual(result["status"], "complete", result)
        call = next(row for row in provider.calls if row["phase"] == "analyze")
        self.assertEqual(call["payload"]["input"]["known_hunk_ids"], ["hunk1", "hunk2"])
        schema = strict_schema(call["schema"])
        self.assertEqual(schema["properties"]["unmapped_hunks"]["items"]["enum"], ["hunk1", "hunk2"])
        self.assertEqual(schema["properties"]["contrasts"]["items"]["properties"]
                         ["mapped_hunks_and_symbols"]["items"]["enum"], ["hunk1", "hunk2"])
        self.assertEqual(schemas.ANALYSIS, original_schema)

    def test_decorated_hunk_identifiers_fail_schema_without_rewriting_response(self):
        for field in ("mapped_hunks_and_symbols", "unmapped_hunks"):
            with self.subTest(field=field):
                decorated = "hunk1 (Store.read)"
                def mutate(phase, response):
                    if phase == "analyze":
                        if field == "unmapped_hunks":
                            response[field] = [decorated]
                        else:
                            response["contrasts"][0][field] = [decorated, "hunk2"]
                    return response
                output = self.root / ("decorated-" + field)
                result = generate(case(), protocol(), "P", 1, FakeProvider(condition="P", mutate=mutate),
                                  self.executor, output)
                self.assertEqual(result["status"], "invalid", result)
                self.assertIn("invalid enum", result["invalid_run_reasons"][0])
                self.assertEqual(result["calls"], 1)
                self.assertEqual(result["processes"], 0)
                saved = (output / "prompts_and_model_settings" / "01-analyze" / "response.json").read_text()
                self.assertIn(decorated, saved)

    def test_analysis_quote_with_added_whitespace_still_fails_verbatim_validation(self):
        def mutate(phase, response):
            if phase == "analyze":
                response["contrasts"][0]["evidence_source_and_span"][0]["quote"] = " " + evidence()[0]["quote"]
            return response
        result = self.run_engine("P", FakeProvider(condition="P", mutate=mutate))
        self.assertEqual(result["status"], "invalid", result)
        self.assertIn("quotation does not match frozen source", result["invalid_run_reasons"][0])
        self.assertEqual(result["calls"], 1)
        self.assertEqual(self.records("citation_resolutions.jsonl"), [])

    def test_unstructured_tests_cannot_bypass_property_ceiling_by_packing(self):
        def mutate(phase, response):
            if phase == "generate":
                first = response["tests"][0]
                second = test_source(name="other")
                first["properties"] += [{**copy.deepcopy(first["properties"][0]), "property_id": "extra"}]
                second["properties"] += [{**copy.deepcopy(second["properties"][0]), "property_id": "extra"}]
                response["tests"].append(second)
            return response
        result = self.run_engine(provider=FakeProvider(mutate=mutate))
        self.assertEqual(result["status"], "invalid")
        self.assertIn("property ceiling", result["invalid_run_reasons"][0])

    def test_context_ceiling_stops_without_truncation_or_request(self):
        provider = FakeProvider()
        result = self.run_engine(provider=provider, budgets={"max_context_bytes": 50})
        self.assertEqual(result["status"], "budget_exhausted")
        self.assertEqual(result["calls"], 0)
        self.assertEqual(provider.calls, [])

    def test_limits_and_unsupported_test_shapes_fail_closed(self):
        for key, value in (("max_calls", 9), ("max_rounds", 4), ("max_processes", 61),
                           ("max_tests", 4), ("max_properties", 4), ("final_repeats", 1),
                           ("max_total_tokens", 0)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate_budgets(protocol(**{key: value}))
        sources = {"issue": case()["public_context"]["issue"]}
        for source in ("def test_scenario(observe):\n    assert True\n",
                       "def test_scenario():\n    pass\n",
                       "def test_scenario(observe):\n    pass\ndef test_hidden():\n    pass\n"):
            proposal = test_source()
            proposal["source"] = source
            with self.subTest(source=source), self.assertRaises(InvalidRun):
                validate_test(proposal, sources)


if __name__ == "__main__":
    unittest.main()
