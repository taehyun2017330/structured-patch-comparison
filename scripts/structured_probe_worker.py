"""One offline probe in an isolated process, with bounded Requests-only tracing.

This is infrastructure, not an assertion oracle. Only an AssertionError raised
while invoking the named test is a failure; harness errors remain unknown.
"""
import argparse
import importlib
import importlib.metadata
import importlib.util
import inspect
import json
import math
import os
from pathlib import Path
import platform
import runpy
import socket
import sys


MAX_TRACE_EVENTS = 2000
MAX_OBSERVATIONS = 256
NETWORK_ERROR = "STRUCTURED_PROBE_NETWORK_BLOCKED"
TARGETS = {
    "requests/utils.py": {"select_proxy"},
    "requests/adapters.py": {"proxy_manager_for", "proxy_headers"},
}


class HarnessError(RuntimeError):
    pass


class TraceLimitError(HarnessError):
    pass


def _type_name(value):
    return type(value).__name__


def json_safe(value, depth=0):
    """Snapshot small builtin values without object reprs or arbitrary traversal."""
    value_type = type(value)
    if value is None or value_type in (bool, int):
        return value
    if value_type is float:
        return value if math.isfinite(value) else {"type": "float", "value": str(value)}
    if value_type is str:
        return value if len(value) <= 2048 else value[:2048] + "[truncated]"
    if depth >= 5:
        return {"type": _type_name(value), "truncated": True}
    if value_type in (list, tuple):
        result = [json_safe(item, depth + 1) for item in value[:64]]
        if len(value) > 64:
            result.append({"truncated_items": len(value) - 64})
        return result
    if value_type is dict:
        # JSON objects require string keys. Exotic mappings are represented by
        # type only; do not call user-defined repr/str methods for their keys.
        if not all(type(key) is str for key in value):
            return {"type": "dict", "non_string_keys": True}
        keys = sorted(value)
        result = {key: json_safe(value[key], depth + 1) for key in keys[:64]}
        if len(keys) > 64:
            result["__truncated_items__"] = len(keys) - 64
        return result
    return {"type": _type_name(value)}


def _object_fields(value):
    try:
        fields = object.__getattribute__(value, "__dict__")
    except (AttributeError, TypeError):
        return {}
    return fields if type(fields) is dict else {}


def manager_snapshot(value):
    """Capture only proxy-header fields, never arbitrary manager state."""
    fields = _object_fields(value)
    result = {"type": _type_name(value)}
    for name in ("proxy_headers", "_proxy_headers"):
        if name in fields:
            result[name] = json_safe(fields[name])
    pool = fields.get("connection_pool_kw")
    if type(pool) is dict:
        headers = {name: json_safe(pool[name]) for name in ("proxy_headers", "_proxy_headers") if name in pool}
        if headers:
            result["connection_pool_kw"] = headers
    return result


def local_snapshot(frame):
    local = frame.f_locals
    result = {name: json_safe(local[name]) for name in ("proxy", "proxy_headers") if name in local}
    if "manager" in local:
        result["manager"] = manager_snapshot(local["manager"])
    owner = _object_fields(local.get("self"))
    managers = owner.get("proxy_manager")
    proxy = local.get("proxy")
    if type(managers) is dict and type(proxy) is str:
        result["cache_present"] = proxy in managers
        if proxy in managers:
            result["cached_manager"] = manager_snapshot(managers[proxy])
    return result


class NetworkGuard:
    """Patch methods, preserving socket.socket for ssl's class inheritance."""

    def __init__(self):
        self.triggered = False
        self.operations = []
        self.count = 0

    def _block(self, operation):
        def blocked(*args, **kwargs):
            self.triggered = True
            self.count += 1
            if len(self.operations) < 64:
                self.operations.append(operation)
            raise RuntimeError(NETWORK_ERROR + ": " + operation)
        return blocked

    def install(self):
        for name in ("create_connection", "getaddrinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr", "getnameinfo"):
            if hasattr(socket, name):
                setattr(socket, name, self._block("socket." + name))
        for name in ("connect", "connect_ex", "sendto", "sendmsg", "bind", "listen", "accept"):
            if hasattr(socket.socket, name):
                setattr(socket.socket, name, self._block("socket.socket." + name))


class TargetTrace:
    def __init__(self, checkout):
        self.files = {str((checkout / path).resolve()): path for path in TARGETS}
        self.events = []
        self.line_sets = {}
        self.call_counts = {}
        self.calls = {}
        self.next_call_id = 1
        self.overflow = False

    def __call__(self, frame, event, arg):
        if event not in ("call", "line", "return", "exception"):
            return None
        path = self.files.get(frame.f_code.co_filename)
        if path is None:
            # Imported code normally has an absolute filename. Resolve only
            # unfamiliar filenames, allowing relative compiler filenames too.
            path = self.files.get(str(Path(frame.f_code.co_filename).resolve()))
        function = frame.f_code.co_name
        if path is None or function not in TARGETS[path]:
            return None
        if len(self.events) >= MAX_TRACE_EVENTS:
            self.overflow = True
            raise TraceLimitError("Trace exceeded %d events" % MAX_TRACE_EVENTS)
        key = path + ":" + function
        frame_id = id(frame)
        if event == "call":
            self.calls[frame_id] = self.next_call_id
            self.next_call_id += 1
            self.call_counts[key] = self.call_counts.get(key, 0) + 1
        entry = {
            "path": path,
            "function": function,
            "call_id": self.calls.get(frame_id),
            "event": event,
            "line": frame.f_lineno,
            "locals": local_snapshot(frame),
        }
        if event == "line":
            self.line_sets.setdefault(key, set()).add(frame.f_lineno)
        elif event == "return":
            if function == "proxy_manager_for" and arg is not None:
                entry["return_value"] = manager_snapshot(arg)
            else:
                entry["return_value"] = json_safe(arg)
            self.calls.pop(frame_id, None)
        elif event == "exception":
            entry["exception"] = {"type": arg[0].__name__, "message": str(arg[1])[:2048]}
        self.events.append(entry)
        return self


def _within(path, checkout):
    if not path:
        return False
    try:
        Path(path).resolve().relative_to(checkout)
    except (ValueError, OSError):
        return False
    return True


def _exception(exc, checkout):
    frames = []
    tb = exc.__traceback__
    while tb is not None and len(frames) < 32:
        path = tb.tb_frame.f_code.co_filename
        if _within(path, checkout):
            path = str(Path(path).resolve().relative_to(checkout))
        frames.append({"path": path, "line": tb.tb_lineno, "function": tb.tb_frame.f_code.co_name})
        tb = tb.tb_next
    return {"type": type(exc).__name__, "message": str(exc)[:2048], "traceback": frames}


def environment(requests_module=None):
    dependencies = {}
    for name in ("requests", "urllib3", "idna", "charset_normalizer", "certifi"):
        module = requests_module if name == "requests" else sys.modules.get(name)
        version = getattr(module, "__version__", None) if module else None
        source = "imported_module" if version is not None else "distribution_metadata"
        if version is None:
            try:
                version = importlib.metadata.version(name)
            except importlib.metadata.PackageNotFoundError:
                source = "unavailable"
        dependencies[name] = {
            "version": json_safe(version),
            "version_source": source,
            "import_path": getattr(module, "__file__", None) if module else None,
        }
    return {
        "python_version": platform.python_version(),
        "python_implementation": platform.python_implementation(),
        "python_executable": sys.executable,
        "platform": platform.platform(),
        "python_hash_seed": os.environ.get("PYTHONHASHSEED"),
        "dont_write_bytecode": sys.dont_write_bytecode,
        "dependencies": dependencies,
    }


def run_probe(checkout, tests, function):
    checkout = Path(checkout).resolve()
    trace = TargetTrace(checkout)
    guard = NetworkGuard()
    observations = []
    requests_module = None
    result = {
        "schema_version": 1,
        "status": "unknown",
        "kind": "harness",
        "phase": "import",
        "function": function,
        "package_import_path": None,
    }

    def observe(label, value):
        if type(label) is not str:
            raise HarnessError("observe label must be a string")
        if len(observations) >= MAX_OBSERVATIONS:
            raise HarnessError("Observation limit exceeded")
        observations.append({"label": json_safe(label), "value": json_safe(value)})

    try:
        sys.dont_write_bytecode = True
        sys.path.insert(0, str(checkout))
        guard.install()
        spec = importlib.util.find_spec("requests")
        if spec is None or not _within(spec.origin, checkout):
            raise HarnessError("Requests import does not resolve inside checkout")
        requests_module = importlib.import_module("requests")
        result["package_import_path"] = getattr(requests_module, "__file__", None)
        if not _within(result["package_import_path"], checkout):
            raise HarnessError("Imported Requests is outside checkout")
        result["phase"] = "harness"
        namespace = runpy.run_path(str(Path(tests).resolve()), init_globals={"observe": observe})
        test = namespace.get(function)
        if not callable(test):
            raise HarnessError("Named test is missing or not callable: " + function)
        result["phase"] = "function"
        sys.settrace(trace)
        try:
            returned = test()
            if inspect.isawaitable(returned) or inspect.isgenerator(returned):
                if hasattr(returned, "close"):
                    returned.close()
                raise HarnessError("Named test must execute synchronously")
        finally:
            sys.settrace(None)
        result.update(status="pass", kind="completed")
    except BaseException as exc:
        sys.settrace(None)
        result["exception"] = _exception(exc, checkout)
        if isinstance(exc, AssertionError) and result["phase"] == "function":
            result.update(status="fail", kind="assertion")
        else:
            result.update(status="unknown", kind=type(exc).__name__)
    finally:
        if guard.triggered:
            result.update(status="unknown", kind="network_guard")
        elif trace.overflow:
            result.update(status="unknown", kind="trace_overflow")
        result.update(
            observations=observations,
            trace=trace.events,
            line_sets={key: sorted(value) for key, value in sorted(trace.line_sets.items())},
            call_counts=dict(sorted(trace.call_counts.items())),
            trace_overflow=trace.overflow,
            network_guard_triggered=guard.triggered,
            network_guard_operations=guard.operations,
            network_guard_count=guard.count,
            environment=environment(requests_module),
        )
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", required=True, type=Path)
    parser.add_argument("--tests", required=True, type=Path)
    parser.add_argument("--function", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    # Reserve the output first: an existing evidence path prevents execution.
    with args.output.open("x", encoding="utf-8") as output:
        result = run_probe(args.checkout, args.tests, args.function)
        json.dump(result, output, indent=2, sort_keys=True, allow_nan=False)
        output.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
