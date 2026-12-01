"""Deterministic fake model transport for synthetic engineering checks ONLY.

This adapter performs no inference, makes no external calls, and reads no files.
It constructs predetermined schema responses from a PUBLIC_EXAMPLE JSON marker
in the supplied public issue. It is not a baseline or evidence of LLM quality.
"""
import ast
import json
import re
import sys
import textwrap


MODEL = "synthetic-fixture-v1"


def _example(payload):
    issue = payload.get("issue", "")
    for line in issue.splitlines():
        if line.startswith("PUBLIC_EXAMPLE: "):
            example = json.loads(line[len("PUBLIC_EXAMPLE: "):])
            if not isinstance(example, dict) or not all(key in example for key in ("module", "callable", "args", "expected")):
                raise ValueError("Malformed public simulation marker")
            if not re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*", example["module"]):
                raise ValueError("Invalid simulation module")
            if not re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?", example["callable"]):
                raise ValueError("Only a function or zero-argument class fixture is supported")
            return example
    raise ValueError("This fake adapter only accepts an explicit PUBLIC_EXAMPLE marker")


def _citation(payload):
    issue = payload["issue"]
    quote = issue.splitlines()[0]
    for source in payload.get("sources", []):
        if quote in source.get("text", ""):
            return {"source_id": source["id"], "quote": quote}
    # The orchestrator exposes the issue as source_id=issue. This fallback also
    # makes the adapter protocol easy to inspect in an isolated stdin invocation.
    return {"source_id": "issue", "quote": quote}


def _matches(unit, example):
    return unit.get("qualified_name") == example["callable"] and unit.get("path") == example["module"].replace(".", "/") + ".py"


def _witnesses(unit):
    witnesses = []
    for candidate_id, alternative in unit.get("alternatives", {}).items():
        changed = set(alternative.get("changed_lines", []))
        source = alternative.get("source") or ""
        start = alternative.get("start") or 1
        returns = []
        for node in ast.walk(ast.parse(textwrap.dedent(source))):
            if isinstance(node, ast.Return):
                line = start + node.lineno - 1
                if line in changed:
                    returns.append(line)
        if changed and not returns:
            raise ValueError("Synthetic adapter requires one changed return operation")
        if len(returns) > 1:
            raise ValueError("Synthetic adapter cannot choose among multiple return branches")
        witnesses.append({"candidate_id": candidate_id, "lines": returns})
    return witnesses


def respond(packet):
    payload = packet["input"]
    example = _example(payload)
    support = [_citation(payload)]
    phase = packet["phase"]
    if phase == "discover":
        decisions = []
        for unit in payload["inventory"]:
            match = _matches(unit, example) and unit.get("mapping_status") == "mapped"
            decisions.append({
                "unit_id": unit["unit_id"], "disposition": "investigate" if match else "abstain",
                "relevance": "R1" if match else "R3",
                "reason": "Deterministic simulation: the public example names this callable." if match else "Deterministic simulation has no public example for this unit.",
                "hypothesis": "Calling the named target with the public example inputs satisfies the stated result.",
                "behavioral_contrast": "The candidate return expressions may differ on the documented example input.",
                "alignment_reason": "The public callable name matches the base-anchored unit and its alternatives.",
                "support": support, "call_path_support": support,
            })
        return {"decisions": decisions}
    if phase == "design":
        unit = payload["unit"]
        if not _matches(unit, example):
            raise ValueError("Synthetic adapter cannot design for an unrelated unit")
        parts = example["callable"].split(".")
        if len(parts) == 1:
            code = "from {module} import {name}\n\ndef run_case():\n    check_call('C1', {name})\n".format(module=example["module"], name=parts[0])
        else:
            code = "from {module} import {klass}\n\ndef run_case():\n    fixture = {klass}()\n    check_call('C1', fixture.{method})\n".format(module=example["module"], klass=parts[0], method=parts[1])
        return {"test_code": code,
                "checks": [{"id": "C1", "args": example["args"], "kwargs": {}, "expected": example["expected"],
                            "expected_exception": None, "allow_exception_failure": True}],
                "expectation": "Use the exact expected value published in the synthetic issue example.",
                "input_rationale": "The public example explicitly supplies these valid inputs and says they must not raise.",
                "observation_rationale": "The runner observes the actual named function or bound method return directly.",
                "support": support, "witnesses": _witnesses(unit)}
    if phase == "review":
        return {"status": "admitted", "reason": "Deterministic simulation admission for the explicit public example; this is not an independent model review.",
                "input_supported": True, "expectation_supported": True, "issue_relevant": True,
                "observation_valid": True, "no_unjustified_implementation_requirement": True,
                "exception_policy_supported": True, "support": support, "additional_context": []}
    if phase == "revise":
        raise ValueError("The deterministic fixture does not simulate revisions")
    raise ValueError("Unknown simulation phase")


def main():
    packet = json.load(sys.stdin)
    envelope = {"model": MODEL, "usage": {"input_tokens": 0, "output_tokens": 0}, "cost_usd": None,
                "response": respond(packet)}
    print(json.dumps(envelope, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
