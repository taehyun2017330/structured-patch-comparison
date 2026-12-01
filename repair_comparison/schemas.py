"""Strict model-facing schemas. Behavioral truth still requires substantive review."""

from .wire import OBSERVATION_VALUE


def obj(properties, required=None):
    return {"type": "object", "properties": properties,
            "required": list(properties) if required is None else required,
            "additionalProperties": False}


def array(items, maximum=3, minimum=0):
    return {"type": "array", "items": items, "maxItems": maximum, "minItems": minimum}


TEXT = {"type": "string", "minLength": 1}
BOOL = {"type": "boolean"}
INTEGER = {"type": "integer"}
CITATION = obj({"source_id": TEXT, "start_line": INTEGER, "end_line": INTEGER, "quote": TEXT})
EVIDENCE = array(CITATION, 12, 1)
TRACE_TARGET = obj({"target_id": TEXT, "path": TEXT, "symbol": TEXT, "lines": array(INTEGER, 100)})
PROPERTY = obj({"property_id": TEXT, "requirement": TEXT, "expectation": TEXT,
                "expected": OBSERVATION_VALUE, "evidence": EVIDENCE, "observation_description": TEXT,
                "target_ids": array(TEXT, 20, 1), "requires_success": BOOL})
TEST = obj({"test_id": TEXT, "scenario_description": TEXT, "source": TEXT,
            "properties": array(PROPERTY, 3, 1), "trace_targets": array(TRACE_TARGET, 20, 1)})
SUITE_CHANGE = obj({"action": {"type": "string", "enum": ["remove", "supersede"]},
    "test_version_id": TEXT, "replacement_test_id": {"type": ["string", "null"]},
    "reason_code": {"type": "string", "enum": ["invalid_scenario", "unsupported_expectation",
        "irrelevant_requirement", "redundant_coverage", "budget_priority", "improved_scenario"]},
    "reason": TEXT, "evidence": array(CITATION, 12)})
GENERATION = obj({"decision": {"type": "string", "enum": ["update", "replace", "stop"]},
                  "reason": TEXT, "tests": array(TEST), "suite_changes": array(SUITE_CHANGE)})
STRUCTURED_TEST = obj({**TEST["properties"], "plan_id": TEXT})
STRUCTURED_GENERATION = obj({**GENERATION["properties"], "tests": array(STRUCTURED_TEST)})

CONTRAST = obj({"contrast_id": TEXT,
    "mapped_hunks_and_symbols": array(TEXT, 100),
    "candidate_alternatives": array(obj({"candidate_id": TEXT, "behavior": TEXT}), 2, 2),
    "behavioral_difference_type": {"type": "string", "enum": ["condition", "transformation", "state",
        "operation_order", "interaction", "exception", "representation", "other"]},
    "issue_or_regression_requirement": TEXT, "evidence_source_and_span": EVIDENCE,
    "required_state_or_call_sequence": array(TEXT, 30),
    "predicted_effect_per_candidate": array(obj({"candidate_id": TEXT, "effect": TEXT}), 2, 2),
    "proposed_observation": TEXT,
    "relevance_status": {"type": "string", "enum": ["supported", "unresolved", "excluded"]},
    "unresolved_assumptions": array(TEXT, 30), "exclusion_or_priority_reason": TEXT})
ANALYSIS = obj({"contrasts": array(CONTRAST), "unmapped_hunks": array(TEXT, 1000), "limitations": array(TEXT, 30)})

PLAN = obj({"plan_id": TEXT, "contrast_id": TEXT, "setup": TEXT,
            "actions_and_ordering": array(TEXT, 30, 1), "observation_point": TEXT,
            "expected_property": TEXT, "evidence": EVIDENCE,
            "scope_reason": TEXT, "dependency_simulation": TEXT})
PLANNING = obj({"plans": array(PLAN), "reason": TEXT})

REVIEW = obj({"test_version_id": TEXT,
    "verdict": {"type": "string", "enum": ["admit", "reject", "unresolved"]},
    "reason": TEXT, "evidence": EVIDENCE, "supported_scenario": BOOL,
    "relevant_requirement": BOOL, "supported_expectation": BOOL,
    "observation_checks_requirement": BOOL, "implementation_independent": BOOL,
    "property_accounting_complete": BOOL})
REVIEWS = obj({"reviews": array(REVIEW)})
