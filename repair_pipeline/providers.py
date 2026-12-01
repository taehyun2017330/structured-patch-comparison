"""Recorded JSON command transport for stateless model calls.

The adapter is an explicitly configured executable, not a shell fragment. Each
request starts a fresh process/cwd. This is operational separation, not a sandbox
against a malicious executable or a guarantee of independence between models.
"""
import json
import math
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import time

from .common import canonical, digest, positive_int, write_json


class ProviderError(RuntimeError):
    pass


def validate(value, schema, at="response"):
    """Validate the deliberately small JSON-schema subset used by our prompts."""
    kind = schema.get("type")
    types = kind if isinstance(kind, list) else [kind]
    def matches(t):
        return {"object": lambda: isinstance(value, dict), "array": lambda: isinstance(value, list),
                "string": lambda: isinstance(value, str), "integer": lambda: type(value) is int,
                "boolean": lambda: type(value) is bool, "null": lambda: value is None,
                "number": lambda: type(value) in (int, float)}[t]()
    if kind and not any(matches(t) for t in types):
        raise ProviderError(at + ": wrong type")
    if "enum" in schema and value not in schema["enum"]:
        raise ProviderError(at + ": invalid enum")
    if isinstance(value, dict):
        if set(schema.get("required", [])) - set(value):
            raise ProviderError(at + ": missing required fields")
        properties = schema.get("properties", {})
        if schema.get("additionalProperties") is False and set(value) - set(properties):
            raise ProviderError(at + ": unknown fields")
        for key, item in value.items():
            if key in properties:
                validate(item, properties[key], at + "." + key)
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0) or len(value) > schema.get("maxItems", 100000):
            raise ProviderError(at + ": wrong array length")
        for index, item in enumerate(value):
            validate(item, schema.get("items", {}), at + "[" + str(index) + "]")
    if isinstance(value, str) and len(value) < schema.get("minLength", 0):
        raise ProviderError(at + ": empty text")
    canonical(value)  # Reject NaN/Infinity, including inside untyped JSON literals.


class CommandProvider:
    def __init__(self, config, output, budget, allow_command=False):
        if not allow_command:
            raise ProviderError("Model command disabled; explicitly authorize the configured adapter")
        self.config = dict(config)
        self.argv = config.get("argv")
        if not isinstance(self.argv, list) or not self.argv or not all(isinstance(x, str) and x for x in self.argv):
            raise ProviderError("Provider argv must be a nonempty argument list")
        if not config.get("model") or config.get("kind") != "command":
            raise ProviderError("Pin provider kind=command and model identifier")
        self.output = Path(output)
        self.output.mkdir(parents=True, exist_ok=False)
        self.budget = dict(budget)
        for name in ("max_calls", "max_tokens", "max_input_bytes", "max_output_bytes", "timeout_seconds"):
            positive_int(self.budget[name], name)
        self.calls = 0
        self.tokens = 0
        self.reported_cost = 0.0
        self.cost_known = True
        self.usage_complete = True
        self.started = time.monotonic()

    def request(self, phase, payload, schema):
        if not self.usage_complete:
            raise ProviderError("Previous adapter call has unaccounted usage; further calls disabled")
        if self.calls >= self.budget["max_calls"] or self.tokens >= self.budget["max_tokens"]:
            raise ProviderError("Model call/token budget exhausted")
        if phase not in ("discover", "design", "review", "revise"):
            raise ProviderError("Unknown generation phase")
        template = (Path(__file__).parent / "prompts" / (phase + ".txt")).read_text()
        packet = {"protocol": "difference-to-test-v1", "phase": phase,
                  "model": self.config["model"], "instructions": template,
                  "input": payload, "response_schema": schema,
                  "remaining_tokens": self.budget["max_tokens"] - self.tokens,
                  "max_response_bytes": self.budget["max_output_bytes"],
                  "fresh_context_required": True}
        encoded = canonical(packet).encode()
        if len(encoded) > self.budget["max_input_bytes"]:
            raise ProviderError("Input exceeds byte ceiling; no silent context truncation")
        self.calls += 1
        directory = self.output / (f"{self.calls:03d}-" + phase)
        directory.mkdir()
        write_json(directory / "request.json", packet)
        (directory / "stdin.json").write_bytes(encoded)
        meta = {"phase": phase, "call": self.calls, "request_sha256": digest(packet),
                "model": self.config["model"], "argv": self.argv, "status": "error",
                "isolation": "Fresh process/cwd and supplied packet; no OS-enforced read boundary",
                "accounting_kind": self.config.get("accounting", "provider_reported"),
                "usage": None, "cost_usd": None}
        started = time.monotonic()
        process = None
        try:
            with tempfile.TemporaryDirectory(prefix="patch-method-model-") as cwd:
                with (directory / "stdin.json").open("rb") as inp, (directory / "stdout.json").open("wb") as out, (directory / "stderr.log").open("wb") as err:
                    process = subprocess.Popen(self.argv, cwd=cwd, stdin=inp,
                                               stdout=out, stderr=err, start_new_session=True,
                                               env=dict(os.environ, PATCH_PIPELINE_CALL_DIR=str(directory.resolve())))
                    while process.poll() is None:
                        if time.monotonic() - started > self.budget["timeout_seconds"]:
                            raise ProviderError("Model adapter timeout")
                        if any((directory / name).stat().st_size > self.budget["max_output_bytes"]
                               for name in ("stdout.json", "stderr.log")):
                            raise ProviderError("Model adapter output ceiling exceeded")
                        time.sleep(0.01)
                    meta["returncode"] = process.returncode
                    if process.returncode:
                        raise ProviderError("Model adapter failed")
                if any((directory / name).stat().st_size > self.budget["max_output_bytes"]
                       for name in ("stdout.json", "stderr.log")):
                    raise ProviderError("Model adapter output ceiling exceeded")
                envelope = json.loads((directory / "stdout.json").read_text())
                if not isinstance(envelope, dict):
                    raise ProviderError("Adapter envelope must be a JSON object")
                canonical(envelope)
                if envelope.get("model") != self.config["model"]:
                    raise ProviderError("Adapter model does not match pinned model")
                usage = envelope.get("usage")
                if not isinstance(usage, dict) or any(type(usage.get(k)) is not int or usage[k] < 0
                                                     for k in ("input_tokens", "output_tokens")):
                    raise ProviderError("Missing model token accounting")
                self.tokens += usage["input_tokens"] + usage["output_tokens"]
                meta["usage"] = usage
                cost = envelope.get("cost_usd")
                if cost is None:
                    self.cost_known = False
                elif type(cost) not in (int, float) or not math.isfinite(cost) or cost < 0:
                    self.cost_known = False
                    raise ProviderError("Invalid cost accounting")
                else:
                    self.reported_cost += cost
                meta["cost_usd"] = cost
                if self.tokens > self.budget["max_tokens"]:
                    raise ProviderError("Reported token ceiling exceeded; no further calls")
                response = envelope["response"]
                validate(response, schema)
                write_json(directory / "response.json", response)
                meta["response_sha256"] = digest(response)
                meta["status"] = "complete"
                return response
        except (OSError, ValueError, KeyError, TypeError, ProviderError) as error:
            meta["error"] = str(error)
            raise ProviderError(str(error)) from error
        finally:
            if process is not None and meta["usage"] is None:
                self.usage_complete = False
                self.cost_known = False
            if process is not None:
                cleanup_issues = []
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                except OSError as error:
                    cleanup_issues.append("process_group: " + str(error))
                    if process.poll() is None:
                        try:
                            process.kill()
                        except OSError as kill_error:
                            cleanup_issues.append("direct_process: " + str(kill_error))
                try:
                    process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    cleanup_issues.append("process termination unconfirmed after one second")
                if cleanup_issues:
                    meta["cleanup_issues"] = cleanup_issues
                    self.usage_complete = False
                    self.cost_known = False
                    if meta["status"] == "complete":
                        meta["status"] = "error"
                        meta["error"] = "Model adapter cleanup could not be confirmed"
            meta["elapsed_seconds"] = round(time.monotonic() - started, 4)
            write_json(directory / "metadata.json", meta)
            # Preserve the primary error (and its evidence) if cleanup also
            # fails. A successful response with uncertain cleanup fails closed.
            if process is not None and cleanup_issues and meta["error"] == "Model adapter cleanup could not be confirmed":
                raise ProviderError(meta["error"])

    def accounting(self):
        return {"calls": self.calls, "reported_tokens": self.tokens,
                "usage_complete": self.usage_complete,
                "reported_cost_usd": self.reported_cost if self.cost_known else None,
                "accounting_kind": self.config.get("accounting", "provider_reported"),
                "limits": self.budget,
                "token_limit_enforcement": "Stop on reported overrun; adapter must honor request remaining_tokens",
                "fresh_process_per_call": True}
