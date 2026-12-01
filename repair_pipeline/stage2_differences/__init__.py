"""Executable discovery, test design, blinded review, and bounded revision."""
import ast
import copy
from pathlib import Path

from ..common import canonical, digest, positive_int, write_json
from ..execution import execute_test, validate_checks
from ..providers import ProviderError
from .schemas import DISCOVERY, DESIGN, REVIEW, REVISION


CHECKLIST = ("input_supported", "expectation_supported", "issue_relevant", "observation_valid",
             "no_unjustified_implementation_requirement", "exception_policy_supported")


def cited(citations, sources, required=True):
    lookup = {item["id"]: item["text"] for item in sources}
    if required and not citations:
        raise ValueError("Expected behavior needs public evidence citations")
    for citation in citations:
        if citation["source_id"] not in lookup or not citation["quote"].strip():
            raise ValueError("Unknown or empty public citation")
        if citation["quote"] not in lookup[citation["source_id"]]:
            raise ValueError("Citation is not a verbatim span of supplied public evidence")


def validate_test(source):
    tree = ast.parse(source)
    functions = [node for node in tree.body if isinstance(node, ast.FunctionDef)]
    if len(functions) != 1 or functions[0].name != "run_case":
        raise ValueError("Test must define exactly run_case()")
    function = functions[0]
    if function.args.args or function.args.posonlyargs or function.args.kwonlyargs or function.args.vararg or function.args.kwarg or function.decorator_list:
        raise ValueError("run_case must be synchronous, undecorated, and zero-argument")
    if any(not isinstance(node, (ast.Import, ast.ImportFrom, ast.FunctionDef)) for node in tree.body):
        raise ValueError("Only imports and run_case may appear at module scope")
    forbidden_imports = {"os", "sys", "subprocess", "socket", "pathlib", "builtins", "inspect",
                         "importlib", "ctypes", "multiprocessing", "threading", "shutil", "tempfile"}
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assert, ast.Raise, ast.Try, ast.With, ast.AsyncWith,
                             ast.For, ast.AsyncFor, ast.While, ast.AsyncFunctionDef,
                             ast.Lambda, ast.ClassDef, ast.Global, ast.Nonlocal,
                             ast.ListComp, ast.DictComp, ast.SetComp, ast.GeneratorExp)):
            raise ValueError("Unsupported generated control/fixture construction: " + type(node).__name__)
        if isinstance(node, ast.FunctionDef) and node is not function:
            raise ValueError("Generated helper functions are not supported")
        if isinstance(node, ast.Import):
            imports = [item.name for item in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                raise ValueError("Use absolute project imports")
            imports = [node.module or ""]
        else:
            imports = []
        if any(name.split(".")[0] in forbidden_imports for name in imports):
            raise ValueError("Unsupported generated import")
        if isinstance(node, ast.Attribute) and node.attr.startswith("_"):
            raise ValueError("Reflection/private target access is not supported")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in {
                "exec", "eval", "open", "compile", "__import__", "getattr", "setattr", "delattr", "globals", "locals"}:
            raise ValueError("Dynamic execution/reflection is not supported")
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(not isinstance(target, ast.Name) or target.id == "check_call" for target in targets):
                raise ValueError("Target mutation/instrumentation replacement is not supported")
    return source


def normalize_checks(checks):
    result = copy.deepcopy(checks)
    for check in result:
        if check.get("expected_exception") is not None:
            if check.get("expected") is not None:
                raise ValueError("Exception assertions cannot also expect a returned value")
            check.pop("expected", None)
    validate_checks(result)
    return result


def same_test_body(original, revised):
    """Only imports/formatting can change; constructor/receiver inputs are frozen."""
    def body(source):
        tree = ast.parse(source)
        return [ast.dump(node, include_attributes=False) for node in tree.body
                if not isinstance(node, (ast.Import, ast.ImportFrom))]
    if body(original) != body(revised):
        raise ValueError("Revision changed test body/fixture inputs; v1 permits import repair only")


def targets_for(unit, design, order):
    witnesses = design["witnesses"]
    if len(witnesses) != len(order) or {x["candidate_id"] for x in witnesses} != set(order):
        raise ValueError("Witnesses must cover every candidate exactly once")
    result = {"base": [{"path": unit["path"], "qualified_name": unit["qualified_name"], "witness_lines": []}]}
    by_id = {item["candidate_id"]: item["lines"] for item in witnesses}
    for cid in order:
        alt = unit["alternatives"][cid]
        lines = by_id[cid]
        if len(lines) != len(set(lines)) or any(type(x) is not int or not alt["start"] <= x <= alt["end"] for x in lines):
            raise ValueError("Witness outside mapped candidate function")
        if alt["hunks"]:
            allowed = set(alt["changed_lines"] or alt["witness_lines"])
            if not lines or (allowed and not set(lines).issubset(allowed)):
                raise ValueError("Changed implementation needs a supported operation witness")
        elif lines:
            raise ValueError("Unchanged alternative uses function reach, not invented changed-line witnesses")
        result[cid] = [{"path": alt.get("path") or unit["path"], "qualified_name": unit["qualified_name"],
                        "witness_lines": lines}]
    return result


def review_packet(issue, sources, design):
    # Deliberate allowlist: no unit, contrast, patches, source identity, candidate
    # IDs, candidate witness lines, execution outcomes, or reserved artifacts.
    return {"issue": issue, "sources": sources, **{key: design[key] for key in (
        "test_code", "checks", "expectation", "input_rationale", "observation_rationale", "support")}}


def more_context(paths, sources, base, ceiling):
    result = copy.deepcopy(sources)
    ids = {item["id"] for item in result}
    base = Path(base).resolve()
    for name in paths:
        relative = Path(name)
        path = base / relative
        if relative.is_absolute() or ".." in relative.parts or path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(base):
            raise ValueError("Reviewer requested unavailable/non-original context")
        if any(part.startswith(".") for part in relative.parts) or path.suffix not in (".py", ".txt", ".md", ".rst"):
            raise ValueError("Unsupported public context file")
        source_id = "source:" + relative.as_posix()
        if source_id not in ids:
            result.append({"id": source_id, "path": relative.as_posix(), "text": path.read_text()})
            ids.add(source_id)
    if sum(len(x["text"].encode()) for x in result) > ceiling:
        raise ValueError("Public context byte ceiling exceeded")
    return result


def review(provider, issue, sources, design, output, base, ceiling, completion_allowed=True, forbidden_ids=()):
    packet = review_packet(issue, sources, design)
    if any(value in canonical(packet) for value in forbidden_ids):
        raise ValueError("Candidate identity leaked into reviewer input")
    write_json(output / "review-packet.json", packet)
    decision = provider.request("review", packet, REVIEW)
    write_json(output / "review-initial.json", decision)
    if decision["status"] == "needs_context" and completion_allowed:
        sources = more_context(decision["additional_context"], sources, base, ceiling)
        packet = review_packet(issue, sources, design)
        if any(value in canonical(packet) for value in forbidden_ids):
            raise ValueError("Candidate identity leaked into completed reviewer input")
        write_json(output / "review-packet-completed.json", packet)
        decision = provider.request("review", packet, REVIEW)
    if decision["status"] == "needs_context":
        decision = {**decision, "status": "abstain", "reason": "Context-completion limit: " + decision["reason"]}
    if decision["status"] == "admitted":
        cited(decision["support"], sources)
        if not all(decision[name] for name in CHECKLIST) or decision["additional_context"]:
            raise ValueError("Admission conflicts with assertion-review checklist")
    write_json(output / "review.json", decision)
    return decision


def run(manifest, provider, output, config):
    """Use the same prompts/state machine for any mapped Python case manifest."""
    if manifest["status"] != "ready":
        raise ValueError("Stage 1 did not produce an eligible pool")
    config = dict(config)
    for key in ("max_units", "max_processes", "timeout_seconds", "max_context_bytes"):
        positive_int(config[key], key)
    if config.get("max_revisions") not in (0, 1) or config.get("repeats") != 2:
        raise ValueError("Protocol v1 permits two repeats and at most one fixture revision")
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    sources = manifest["public_context"]
    order = [item["candidate_id"] for item in manifest["candidates"]]
    checkouts = {"base": manifest["base_checkout"], **{item["candidate_id"]: item["checkout"] for item in manifest["candidates"]}}
    units = {unit["unit_id"]: unit for unit in manifest["inventory"]}
    summary = {"schema_version": 1, "stage": "stage2_differences", "status": "complete", "units": [],
               "process_count": 0, "process_slots_reserved": 0, "limits": config, "model_accounting": None,
               "semantic_judgment": "Configured model via fixed prompts; no claim of oracle correctness"}
    needed = 2 * len(checkouts)
    try:
        discovery = provider.request("discover", {"issue": manifest["issue"], "sources": sources,
                                     "inventory": list(units.values())}, DISCOVERY)
        write_json(output / "discovery.json", discovery)
        decisions = discovery["decisions"]
        if len(decisions) != len(units) or {x["unit_id"] for x in decisions} != set(units):
            raise ValueError("Discovery must account for every syntactic unit exactly once")
        decisions.sort(key=lambda item: (item["relevance"], item["unit_id"]))
        investigated = 0
        for decision in decisions:
            uid = decision["unit_id"]
            unit = units[uid]
            record = {"test_id": uid, "unit_id": uid, "decision": decision,
                      "admission": "abstain", "completed": False, "outcomes": {}, "attempts": [],
                      "stop_reason": None}
            summary["units"].append(record)
            directory = output / uid
            directory.mkdir()
            try:
                if decision["disposition"] == "abstain" or decision["relevance"] == "R3":
                    record["stop_reason"] = "not_supported_for_selection"
                    continue
                if unit["mapping_status"] != "mapped" or unit["qualified_name"] == "<module>":
                    record["stop_reason"] = "unresolved_alignment"
                    continue
                if investigated >= config["max_units"]:
                    record["stop_reason"] = "unit_budget"
                    continue
                cited(decision["support"], sources)
                if decision["relevance"] == "R1" and not any(x["source_id"] == "issue" for x in decision["support"]):
                    raise ValueError("R1 requires explicit issue evidence")
                if decision["relevance"] == "R2":
                    cited(decision["call_path_support"], sources)
                    if not any(x["source_id"].startswith("source:") for x in decision["call_path_support"]):
                        raise ValueError("R2 requires original-code call-path evidence")
                investigated += 1
                design = provider.request("design", {"issue": manifest["issue"], "sources": sources,
                                           "unit": unit, "hypothesis": decision}, DESIGN)
                validate_test(design["test_code"])
                cited(design["support"], sources)
                design["checks"] = normalize_checks(design["checks"])
                targets = targets_for(unit, design, order)
                write_json(directory / "design.json", design)
                write_json(directory / "targets.json", targets)
                for revision in range(config["max_revisions"] + 1):
                    attempt_dir = directory / ("r" + str(revision))
                    attempt_dir.mkdir()
                    attempt = {"revision": revision, "test_sha256": digest(design["test_code"]),
                               "checks_sha256": digest(design["checks"]), "status": "pending"}
                    record["attempts"].append(attempt)
                    reviewed = review(provider, manifest["issue"], sources, design, attempt_dir,
                                      manifest["base_checkout"], config["max_context_bytes"], revision == 0,
                                      tuple(order) + tuple(item["sha256"] for item in manifest["candidates"] if "sha256" in item))
                    attempt["review"] = reviewed
                    if reviewed["status"] != "admitted":
                        if revision == 0:
                            record["admission"] = reviewed["status"]
                        record["stop_reason"] = "not_admitted" if revision == 0 else "revision_not_admitted"
                        attempt["status"] = "not_executed"
                        break
                    record["admission"] = "admitted"
                    if summary["process_slots_reserved"] + needed > config["max_processes"]:
                        record["stop_reason"] = "execution_budget"
                        record["outcomes"] = {cid: "unknown" for cid in order}
                        attempt["status"] = "not_executed_budget"
                        break
                    frozen = {"design": design, "targets": targets, "review": reviewed,
                              "unit": unit, "checks_sha256": digest(design["checks"]), "revision": revision}
                    write_json(attempt_dir / "freeze.json", frozen)
                    summary["process_slots_reserved"] += needed
                    execution = execute_test(design["test_code"], targets, checkouts, manifest["python"],
                                             attempt_dir / "execution", repeats=2,
                                             timeout_seconds=config["timeout_seconds"], checks=design["checks"],
                                             max_output_bytes=config.get("max_output_bytes", 1048576))
                    summary["process_count"] += execution["process_count"]
                    attempt["status"] = "executed"
                    attempt["execution"] = execution
                    record["outcomes"] = {cid: execution["outcomes"][cid] for cid in order}
                    record["completed"] = execution["completed"]
                    if execution["completed"]:
                        record["discriminates"] = set(record["outcomes"].values()) == {"pass", "fail"}
                        record["stop_reason"] = "completed_distinguishing" if record["discriminates"] else "completed_non_distinguishing"
                        break
                    if revision >= config["max_revisions"]:
                        record["stop_reason"] = "unresolved_revision_limit"
                        break
                    if "fail" in execution["outcomes"].values():
                        record["stop_reason"] = "stable_failure_with_unresolved_evidence"
                        break
                    revised = provider.request("revise", {"issue": manifest["issue"], "sources": sources,
                                               "unit": unit, "hypothesis": decision, "design": design,
                                               "execution": execution}, REVISION)
                    write_json(directory / "revision.json", revised)
                    validate_test(revised["test_code"])
                    same_test_body(design["test_code"], revised["test_code"])
                    design = {**design, "test_code": revised["test_code"]}
            except (ProviderError, ValueError, OSError, SyntaxError, KeyError, TypeError) as error:
                record["stop_reason"] = "invalid_or_unavailable_step"
                record["error"] = type(error).__name__ + ": " + str(error)
                summary["status"] = "partial"
            finally:
                if not record["completed"]:
                    record["outcomes"] = {cid: "unknown" for cid in order}
                write_json(directory / "record.json", record)
    except (ProviderError, ValueError, OSError, KeyError, TypeError) as error:
        summary["status"] = "stopped"
        summary["error"] = type(error).__name__ + ": " + str(error)
        for uid in units.keys() - {item["unit_id"] for item in summary["units"]}:
            summary["units"].append({"test_id": uid, "unit_id": uid, "admission": "abstain", "completed": False,
                                      "outcomes": {cid: "unknown" for cid in order}, "attempts": [], "stop_reason": "discovery_unavailable"})
    summary["model_accounting"] = provider.accounting()
    write_json(output / "results.json", summary)
    return summary


__all__ = ["run", "review_packet", "validate_test", "targets_for"]
