"""Fresh-process worker for reviewed calls into arbitrary Python checkouts.

This is an operational network/process guard, not an adversarial code sandbox.
Only values returned by a declared target supplied to check_call can be evidence.
"""
import argparse
import ast
import copy
import json
import math
import os
from pathlib import Path
import socket
import sys


class ProbeUnknown(Exception):
    """The harness cannot establish an eligible behavioral observation."""


def normalize(value, budget=None):
    """Deterministic bounded JSON observations; no opaque object reprs."""
    if budget is None:
        budget = [1048576]

    def consume(amount):
        budget[0] -= amount
        if budget[0] < 0:
            raise ProbeUnknown("output_limit")

    if value is None or type(value) in (bool, int):
        consume(len(str(value)) + 1)
        return value
    if type(value) is str:
        # Reject oversized strings before JSON escaping allocates a copy.
        if len(value) > budget[0]:
            raise ProbeUnknown("output_limit")
        consume(len(json.dumps(value).encode("utf-8")) + 1)
        return value
    if type(value) is float and math.isfinite(value):
        consume(len(str(value)) + 1)
        return value
    if type(value) in (list, tuple):
        consume(2)
        return [normalize(item, budget) for item in value]
    if type(value) is dict and all(type(key) is str for key in value):
        consume(2)
        result = {}
        for key in sorted(value):
            normalize(key, budget)
            consume(1)
            result[key] = normalize(value[key], budget)
        return result
    raise ProbeUnknown("unsupported_observation_type:" + type(value).__name__)


def _exception(error):
    return {"type": type(error).__module__ + "." + type(error).__qualname__,
            "name": type(error).__name__, "message": str(error)}


def _function_spans(source):
    found = {}

    def visit(node, scope):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                name = scope + [child.name]
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    start = min([child.lineno] + [item.lineno for item in child.decorator_list])
                    found[".".join(name)] = (start, child.lineno, child.end_lineno)
                visit(child, name)
            else:
                visit(child, scope)

    visit(ast.parse(source), [])
    return found


def _resolve_targets(checkout, targets):
    resolved = []
    for index, target in enumerate(targets):
        relative = Path(target["path"])
        if relative.is_absolute() or ".." in relative.parts:
            raise ProbeUnknown("target_path_outside_checkout")
        path = (checkout / relative).resolve()
        if checkout not in path.parents or not path.is_file():
            raise ProbeUnknown("target_source_missing")
        spans = _function_spans(path.read_text(encoding="utf-8"))
        name = target["qualified_name"].replace(".<locals>.", ".")
        if name not in spans:
            raise ProbeUnknown("target_symbol_missing:" + name)
        start, definition_line, end = spans[name]
        lines = target.get("witness_lines", [])
        if any(type(line) is not int or line < start or line > end for line in lines):
            raise ProbeUnknown("witness_outside_target")
        resolved.append({"index": index, "path": relative.as_posix(), "absolute": str(path),
                         "qualified_name": name, "start": start, "definition_line": definition_line, "end": end,
                         "witness_lines": sorted(set(lines))})
    return resolved


def _code_target(code, resolved):
    if code is None:
        return None
    filename = str(Path(code.co_filename).resolve())
    matches = [target for target in resolved
               if filename == target["absolute"] and code.co_firstlineno in (target["start"], target["definition_line"])
               and code.co_name == target["qualified_name"].rsplit(".", 1)[-1]]
    if len(matches) != 1:
        return None
    return matches[0]


def _install_guards(events, max_events=1024):
    """Keep socket.socket a class so dependency type checks remain valid."""
    network_events = {"socket.bind", "socket.connect", "socket.getaddrinfo", "socket.gethostbyname",
                      "socket.gethostbyaddr", "socket.getnameinfo", "socket.sendto"}
    process_events = {"subprocess.Popen", "os.system", "os.posix_spawn", "os.fork", "os.forkpty",
                      "os.exec", "os.spawn", "pty.spawn"}

    def record(kind, operation):
        if len(events) < max_events:
            events.append({"kind": kind, "operation": operation})
        raise ProbeUnknown("PROBE_" + kind.upper() + "_BLOCKED:" + operation)

    def audit(event, args):
        if event in network_events:
            record("network_guard", event)
        if event in process_events:
            record("process_guard", event)

    sys.addaudithook(audit)
    for method in ("connect", "connect_ex", "bind", "send", "sendall", "sendto", "sendmsg",
                   "recv", "recv_into", "recvfrom", "recvfrom_into", "recvmsg", "recvmsg_into",
                   "listen", "accept"):
        if hasattr(socket.socket, method):
            def blocked(*args, _operation="socket.socket." + method, **kwargs):
                record("network_guard", _operation)
            setattr(socket.socket, method, blocked)
    for method in ("create_connection", "create_server", "getaddrinfo", "gethostbyname",
                   "gethostbyname_ex", "gethostbyaddr", "getnameinfo"):
        if hasattr(socket, method):
            def blocked(*args, _operation="socket." + method, **kwargs):
                record("network_guard", _operation)
            setattr(socket, method, blocked)


def _matches_exception(actual, expected):
    spec = {"type": expected} if isinstance(expected, str) else expected
    return (spec["type"] in (actual["type"], actual["name"])
            and ("message" not in spec or actual["message"] == spec["message"]))


def run_probe(checkout, test_path, targets, checks, max_output_bytes=1048576):
    checkout = Path(checkout).resolve()
    test_path = Path(test_path).resolve()
    record = {"schema_version": 1, "status": "unknown", "kind": "uninitialized",
              "observations": [], "trace": [], "reach": [], "guard_events": [],
              "observation_audit": {"declared_check_ids": [item["id"] for item in checks],
                                    "executed_check_ids": [], "eligible": False},
              "sandbox": "operational_guards_not_adversarial_isolation"}
    try:
        resolved = _resolve_targets(checkout, targets)
        if not resolved:
            raise ProbeUnknown("no_targets")
        # Private copies are made before generated code executes. The generated
        # function supplies neither expected values nor call arguments.
        declarations = {item["id"]: copy.deepcopy(item) for item in checks}
        if not declarations:
            raise ProbeUnknown("no_declared_checks")
        active = {"check": None}
        limits = {"exceeded": False, "trace_items": 0}
        max_trace_items = max(1, max_output_bytes // 32)
        observation_budget = [max_output_bytes]
        trace_data = {}
        code_cache = {}
        seen = []
        violations = []

        def trace(frame, event, arg):
            check_id = active["check"]
            if check_id is None or event not in ("call", "line"):
                return trace
            if frame.f_code in code_cache:
                target = code_cache[frame.f_code]
            else:
                target = _code_target(frame.f_code, resolved)
                if len(code_cache) < 1024:
                    code_cache[frame.f_code] = target
            if target is not None:
                if limits["exceeded"]:
                    return trace
                key = (check_id, target["index"])
                if key not in trace_data:
                    limits["trace_items"] += 1
                if limits["trace_items"] > max_trace_items:
                    limits["exceeded"] = True
                    return trace
                entry = trace_data.setdefault(key, {"check_id": check_id, "target_index": target["index"],
                                                    "path": target["path"], "qualified_name": target["qualified_name"],
                                                    "calls": 0, "lines": set()})
                if event == "call":
                    entry["calls"] += 1
                elif event == "line" and frame.f_lineno not in entry["lines"]:
                    limits["trace_items"] += 1
                    if limits["trace_items"] > max_trace_items:
                        limits["exceeded"] = True
                    else:
                        entry["lines"].add(frame.f_lineno)
            return trace

        def check_call(check_id, target_callable):
            if check_id not in declarations or check_id in seen:
                violations.append("undeclared_or_duplicate_check")
                raise ProbeUnknown("undeclared_or_duplicate_check")
            seen.append(check_id)
            declaration = declarations[check_id]
            target = _code_target(getattr(target_callable, "__code__", None), resolved)
            if target is None:
                violations.append("callable_is_not_declared_target")
                raise ProbeUnknown("callable_is_not_declared_target")
            observation = {"check_id": check_id, "target_index": target["index"], "status": "unknown"}
            record["observations"].append(observation)
            active["check"] = check_id
            try:
                value = target_callable(*copy.deepcopy(declaration.get("args", [])),
                                        **copy.deepcopy(declaration.get("kwargs", {})))
            except BaseException as error:
                actual = _exception(error)
                observation.update({"kind": "exception", "exception": actual})
                expected = declaration.get("expected_exception")
                if isinstance(error, ProbeUnknown):
                    observation["reason"] = "guard_or_harness_exception"
                elif expected is not None and _matches_exception(actual, expected):
                    observation["status"] = "pass"
                elif isinstance(error, (OSError, ImportError, SystemExit, KeyboardInterrupt)):
                    observation["reason"] = "environment_or_process_exception"
                elif expected is not None or declaration.get("allow_exception_failure", False):
                    observation["status"] = "fail"
                else:
                    observation["reason"] = "unreviewed_exception_semantics"
            else:
                observation["kind"] = "return"
                try:
                    observation["value"] = normalize(value, observation_budget)
                except ProbeUnknown as error:
                    observation["reason"] = str(error)
                    if str(error) == "output_limit":
                        limits["exceeded"] = True
                else:
                    expected_exception = declaration.get("expected_exception")
                    # Canonical JSON avoids Python's True == 1 equivalence.
                    actual_json = json.dumps(observation["value"], sort_keys=True, allow_nan=False)
                    expected_json = json.dumps(declaration.get("expected"), sort_keys=True, allow_nan=False)
                    observation["status"] = "pass" if expected_exception is None and actual_json == expected_json else "fail"
            finally:
                active["check"] = None
            evidence = trace_data.get((check_id, target["index"]))
            reached = bool(evidence and evidence["calls"] > 0)
            witness = bool(reached and set(target["witness_lines"]).issubset(evidence["lines"]))
            observation["reached_target"] = reached
            observation["witness_satisfied"] = witness
            if not reached or not witness:
                observation["status"] = "unknown"
                observation["reason"] = "target_or_witness_not_reached"
            # Deliberately return no target value: arbitrary assertions in the
            # fixture cannot become selector evidence.
            return None

        source = test_path.read_text(encoding="utf-8")
        os.chdir(checkout)
        sys.path.insert(0, str(checkout))
        _install_guards(record["guard_events"], max(1, min(1024, max_output_bytes // 128)))
        namespace = {"__name__": "generated_probe", "__file__": str(test_path), "check_call": check_call}
        harness_exception = None
        sys.settrace(trace)
        try:
            exec(compile(source, str(test_path), "exec"), namespace)
            function = namespace.get("run_case")
            if not callable(function):
                raise ProbeUnknown("missing_run_case")
            function()
        except BaseException as error:
            harness_exception = _exception(error)
        finally:
            trace_intact = sys.gettrace() is trace
            sys.settrace(None)
        record["trace"] = [dict(entry, lines=sorted(entry["lines"]))
                           for key, entry in sorted(trace_data.items())]
        record["reach"] = [{"target_index": target["index"], "path": target["path"],
                            "qualified_name": target["qualified_name"],
                            "reached": any(entry["target_index"] == target["index"] and entry["calls"] > 0
                                           for entry in record["trace"])} for target in resolved]
        record["observation_audit"]["executed_check_ids"] = seen
        all_observed = len(seen) == len(declarations) and len(record["observations"]) == len(declarations)
        all_reached = all(item["reached"] for item in record["reach"])
        if limits["exceeded"]:
            record["kind"] = "output_limit"
        elif record["guard_events"]:
            record["kind"] = record["guard_events"][0]["kind"]
        elif harness_exception is not None:
            record["kind"] = "harness_error"
        elif violations:
            record["kind"] = violations[0]
        elif not trace_intact:
            record["kind"] = "trace_modified"
        elif not all_observed:
            record["kind"] = "missing_observations"
        elif not all_reached:
            record["kind"] = "target_not_reached"
        elif any(item["status"] == "unknown" for item in record["observations"]):
            record["kind"] = "ineligible_observation"
        else:
            record["status"] = "fail" if any(item["status"] == "fail" for item in record["observations"]) else "pass"
            record["kind"] = "reviewed_checks"
            record["observation_audit"]["eligible"] = True
        if harness_exception is not None:
            record["exception"] = harness_exception
        if violations:
            record["observation_audit"]["violations"] = violations
    except BaseException as error:
        sys.settrace(None)
        record.update({"status": "unknown", "kind": "worker_setup_error", "exception": _exception(error)})
    return record


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args(argv)
    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    limit = manifest.get("max_output_bytes", 1048576)
    result = run_probe(manifest["checkout"], manifest["test_path"], manifest["targets"], manifest["checks"], limit)
    # Bound the raw result before retaining it on disk. The parent independently
    # caps combined stdout, stderr, and this file, including post-exit races.
    encoded, size = [], 0
    for chunk in json.JSONEncoder(indent=2, sort_keys=True, allow_nan=False).iterencode(result):
        size += len(chunk.encode("utf-8"))
        if size + 1 > limit:
            result = {"schema_version": 1, "status": "unknown", "kind": "output_limit",
                      "observations": [], "trace": [], "reach": [], "guard_events": [],
                      "observation_audit": {"eligible": False}}
            encoded = [json.dumps(result, sort_keys=True)]
            break
        encoded.append(chunk)
    Path(args.output).write_text("".join(encoded) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
