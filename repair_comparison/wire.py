"""Direct JSON wire contract and local validation for comparison model calls.

The CLI receives the actual phase schema. There is no JSON serialized inside a
string and no response repair. Expected observation values are native JSON
scalars or arrays nested at most four levels, with at most 1000 entries per array.
Objects are intentionally outside this version's observation-value contract.
"""
import copy
import json
import math


class WireError(ValueError):
    pass


def observation_value_schema(array_depth=4):
    choices = [{"type": kind} for kind in ("null", "boolean", "number", "string")]
    if array_depth:
        choices.append({"type": "array", "items": observation_value_schema(array_depth - 1),
                        "maxItems": 1000})
    return {"anyOf": choices}


OBSERVATION_VALUE = observation_value_schema()
SUPPORTED_KEYS = {"type", "properties", "required", "additionalProperties", "items",
                  "minItems", "maxItems", "minLength", "enum", "anyOf"}
TYPES = {"object", "array", "string", "integer", "number", "boolean", "null"}


def strict_schema(schema):
    """Reject open/unsupported schemas locally, before consuming a model call."""
    def check(node, path):
        if not isinstance(node, dict) or not node:
            raise WireError(path + ": empty/untyped schema is not supported")
        if set(node) - SUPPORTED_KEYS:
            raise WireError(path + ": unsupported schema keywords: " + ", ".join(sorted(set(node) - SUPPORTED_KEYS)))
        if "anyOf" in node:
            if set(node) != {"anyOf"} or not isinstance(node["anyOf"], list) or not node["anyOf"]:
                raise WireError(path + ": anyOf must contain schemas and no sibling keywords")
            for i, child in enumerate(node["anyOf"]):
                check(child, path + ".anyOf[" + str(i) + "]")
            return
        kind = node.get("type")
        kinds = kind if isinstance(kind, list) else [kind]
        if not kinds or len(kinds) != len(set(kinds)) or any(k not in TYPES for k in kinds):
            raise WireError(path + ": unsupported or missing type")
        if "object" in kinds:
            properties = node.get("properties")
            required = node.get("required")
            if (not isinstance(properties, dict) or not isinstance(required, list)
                    or len(required) != len(set(required)) or set(required) != set(properties)
                    or node.get("additionalProperties") is not False):
                raise WireError(path + ": objects require all declared fields and additionalProperties=false")
            for key, child in properties.items():
                check(child, path + ".properties." + key)
        elif any(k in node for k in ("properties", "required", "additionalProperties")):
            raise WireError(path + ": object keywords require object type")
        if "array" in kinds:
            check(node.get("items"), path + ".items")
        elif any(k in node for k in ("items", "minItems", "maxItems")):
            raise WireError(path + ": array keywords require array type")
        if "minLength" in node and "string" not in kinds:
            raise WireError(path + ": minLength requires string type")
        for key in ("minItems", "maxItems", "minLength"):
            if key in node and (type(node[key]) is not int or node[key] < 0):
                raise WireError(path + ": invalid " + key)
        if node.get("minItems", 0) > node.get("maxItems", float("inf")):
            raise WireError(path + ": inconsistent array bounds")
        if "enum" in node and (not isinstance(node["enum"], list) or not node["enum"]):
            raise WireError(path + ": enum must be nonempty")
    check(schema, "schema")
    if schema.get("type") != "object":
        raise WireError("schema: direct response root must be an object")
    json.dumps(schema, allow_nan=False)
    return copy.deepcopy(schema)


def validate(value, schema, at="response"):
    """Validate this module's complete supported subset without coercion."""
    if "anyOf" in schema:
        for branch in schema["anyOf"]:
            try:
                validate(value, branch, at)
                return
            except WireError:
                pass
        raise WireError(at + ": value does not match any allowed alternative")
    kind = schema.get("type")
    kinds = kind if isinstance(kind, list) else [kind]
    matches = {"object": lambda: type(value) is dict, "array": lambda: type(value) is list,
               "string": lambda: type(value) is str, "integer": lambda: type(value) is int,
               "number": lambda: type(value) is int or (type(value) is float and math.isfinite(value)),
               "boolean": lambda: type(value) is bool, "null": lambda: value is None}
    if not kinds or any(k not in matches for k in kinds):
        raise WireError(at + ": unsupported/untyped validation schema")
    if not any(matches[k]() for k in kinds):
        raise WireError(at + ": wrong type")
    if "enum" in schema and not any(type(value) is type(item) and value == item for item in schema["enum"]):
        raise WireError(at + ": invalid enum")
    if type(value) is dict:
        properties = schema.get("properties", {})
        if set(schema.get("required", [])) - set(value):
            raise WireError(at + ": missing required fields")
        if schema.get("additionalProperties") is False and set(value) - set(properties):
            raise WireError(at + ": unknown fields")
        for key, item in value.items():
            if key in properties:
                validate(item, properties[key], at + "." + key)
    if type(value) is list:
        if len(value) < schema.get("minItems", 0) or len(value) > schema.get("maxItems", math.inf):
            raise WireError(at + ": wrong array length")
        for index, item in enumerate(value):
            validate(item, schema["items"], at + "[" + str(index) + "]")
    if type(value) is str and len(value) < schema.get("minLength", 0):
        raise WireError(at + ": empty text")


def decode_response(raw, schema):
    """Decode one strict JSON object; preserve its source bytes outside here."""
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise WireError("response: duplicate object key: " + key)
            result[key] = value
        return result
    def constant(value):
        raise WireError("response: non-JSON numeric constant: " + value)
    value = json.loads(raw, object_pairs_hook=pairs, parse_constant=constant)
    validate(value, schema)
    return value
