"""Versioned model response contracts. Semantic decisions remain reviewable data."""


def obj(properties, required=None):
    return {"type": "object", "properties": properties,
            "required": list(properties) if required is None else required,
            "additionalProperties": False}


TEXT = {"type": "string", "minLength": 1}
CITATION = obj({"source_id": TEXT, "quote": TEXT})
CITATIONS = {"type": "array", "items": CITATION, "maxItems": 12}
DECISION = obj({
    "unit_id": TEXT, "disposition": {"type": "string", "enum": ["investigate", "abstain"]},
    "relevance": {"type": "string", "enum": ["R1", "R2", "R3"]},
    "reason": TEXT, "hypothesis": TEXT, "behavioral_contrast": TEXT,
    "alignment_reason": TEXT, "support": CITATIONS, "call_path_support": CITATIONS,
})
DISCOVERY = obj({"decisions": {"type": "array", "items": DECISION}})
CHECK = obj({
    "id": TEXT, "args": {"type": "array"}, "kwargs": {"type": "object"},
    "expected": {}, "expected_exception": {"type": ["string", "null"]},
    "allow_exception_failure": {"type": "boolean"},
})
DESIGN = obj({
    "test_code": TEXT, "checks": {"type": "array", "items": CHECK, "minItems": 1, "maxItems": 4},
    "expectation": TEXT, "input_rationale": TEXT, "observation_rationale": TEXT,
    "support": CITATIONS,
    "witnesses": {"type": "array", "items": obj({"candidate_id": TEXT, "lines": {
        "type": "array", "items": {"type": "integer"}, "maxItems": 8}})},
})
REVIEW = obj({
    "status": {"type": "string", "enum": ["admitted", "abstain", "rejected", "needs_context"]},
    "reason": TEXT, "input_supported": {"type": "boolean"},
    "expectation_supported": {"type": "boolean"}, "issue_relevant": {"type": "boolean"},
    "observation_valid": {"type": "boolean"}, "no_unjustified_implementation_requirement": {"type": "boolean"},
    "exception_policy_supported": {"type": "boolean"},
    "support": CITATIONS,
    "additional_context": {"type": "array", "items": TEXT, "maxItems": 4},
})
REVISION = obj({"test_code": TEXT, "diagnosis": TEXT, "why_expectation_unchanged": TEXT})
