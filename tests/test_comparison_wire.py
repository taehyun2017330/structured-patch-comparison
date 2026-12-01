"""Offline direct structured-output contract checks; no model requests."""
import copy
import json
import unittest

from repair_comparison import schemas
from repair_comparison.wire import WireError, decode_response, strict_schema, validate, OBSERVATION_VALUE


def fixture():
    source = ('import re\n'
              'def run(observe):\n'
              '    pattern = r\'\\d+\\s+"λ"\'\n'
              '    text = \'12 "λ"\'\n'
              '    observe("wire_property", [bool(re.fullmatch(pattern, text)), "", None, '
              '["line\\nbreak", "tab\\tchar", "quote\\"slash\\\\"]])\n')
    evidence = [{"source_id": "issue", "start_line": 1, "end_line": 1,
                 "quote": "Preserve the native JSON fixture exactly."}]
    return {"decision": "update", "reason": "Transport escaping fixture; not a research test.",
            "suite_changes": [], "tests": [{"test_id": "wire_fixture", "scenario_description": "Native JSON and escaped source round trip.",
            "source": source, "properties": [{"property_id": "wire_property", "requirement": "Preserve fixture values.",
            "expectation": "The supplied nested values remain unchanged.",
            "expected": [True, "", None, ["line\nbreak", "tab\tchar", 'quote"slash\\']],
            "evidence": evidence, "observation_description": "Observe the fixture values directly.",
            "target_ids": ["wire_target"], "requires_success": True}],
            "trace_targets": [{"target_id": "wire_target", "path": "fixture.py", "symbol": "run", "lines": [5]}]}]}


class DirectWireTests(unittest.TestCase):
    def test_all_phase_schemas_are_locally_supported(self):
        for name in ("GENERATION", "STRUCTURED_GENERATION", "ANALYSIS", "PLANNING", "REVIEWS"):
            schema = getattr(schemas, name)
            self.assertEqual(strict_schema(schema), schema, name)

    def test_real_generation_response_round_trips_every_escape_once(self):
        response = fixture()
        raw = json.dumps(response, ensure_ascii=False)
        decoded = decode_response(raw, strict_schema(schemas.GENERATION))
        self.assertEqual(decoded, response)
        namespace = {}
        exec(compile(decoded["tests"][0]["source"], "fixture.py", "exec"), namespace)
        observed = []
        namespace["run"](lambda key, value: observed.append(value))
        self.assertEqual(observed, [response["tests"][0]["properties"][0]["expected"]])
        self.assertNotIn("payload_json", decoded)

    def test_scalar_empty_null_and_control_characters_preserved(self):
        for value in (None, False, True, 0, -0.125, "", 'λ\\"\n\t\b\f\r\x01', [], [[[[None]]]]):
            validate(value, OBSERVATION_VALUE)
            response = fixture()
            response["tests"][0]["properties"][0]["expected"] = value
            self.assertEqual(decode_response(json.dumps(response), schemas.GENERATION), response)

    def test_observation_contract_rejects_objects_and_excess_nesting_without_conversion(self):
        for value in ({}, {"expected": 1}, [[[[[0]]]]], [0] * 1001, float("inf"), float("nan")):
            with self.assertRaises(WireError):
                validate(value, OBSERVATION_VALUE)

    def test_missing_extra_wrong_fields_and_nested_envelope_rejected(self):
        cases = []
        missing = fixture(); del missing["suite_changes"]; cases.append(missing)
        extra = fixture(); extra["extra"] = True; cases.append(extra)
        wrong = fixture(); wrong["tests"] = "[]"; cases.append(wrong)
        cases.append({"payload_json": json.dumps(fixture())})
        for response in cases:
            with self.assertRaises(WireError):
                decode_response(json.dumps(response), schemas.GENERATION)

    def test_malformed_json_is_not_repaired(self):
        with self.assertRaises(ValueError):
            decode_response('{"decision":"update","reason":"\\d"}', schemas.GENERATION)
        with self.assertRaisesRegex(WireError, "duplicate"):
            decode_response('{"decision":"stop","decision":"update"}', schemas.GENERATION)
        with self.assertRaisesRegex(WireError, "numeric constant"):
            decode_response('{"x": NaN}', schemas.GENERATION)

    def test_open_schema_is_rejected_locally(self):
        cases = [{}, {"type": "object"}, {"type": "array", "items": {"type": "string"}},
                 {"type": "object", "properties": {"x": {}}, "required": ["x"], "additionalProperties": False}]
        optional = copy.deepcopy(schemas.GENERATION); optional["required"].pop(); cases.append(optional)
        unsupported = copy.deepcopy(schemas.GENERATION); unsupported["patternProperties"] = {}; cases.append(unsupported)
        for schema in cases:
            with self.assertRaises(WireError):
                strict_schema(schema)

    def test_integer_does_not_accept_boolean(self):
        with self.assertRaises(WireError):
            validate(True, {"type": "integer"})


if __name__ == '__main__':
    unittest.main()
