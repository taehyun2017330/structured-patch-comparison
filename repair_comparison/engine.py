"""Bounded four-condition generation with immutable, version-linked evidence.

Transport and execution are dependency-injected. Neither is called during import.
Native/model isolation is a transport responsibility checked through attestations;
the packet allowlists here do not claim an adversarial information-flow proof.
"""
import ast
import copy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import time

from repair_pipeline.common import canonical, digest, positive_int, write_json
from .wire import validate
from . import schemas


class InvalidRun(ValueError):
    """A protocol, evidence, isolation or provider-accounting violation."""


class BudgetStop(RuntimeError):
    """A prospective budget stop; already recorded evidence is retained."""


def now():
    return datetime.now(timezone.utc).isoformat()


def source_hash(source):
    return hashlib.sha256(source.encode("utf-8")).hexdigest()


def _identifier(value, name):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}", value):
        raise InvalidRun("Unsafe or missing " + name)
    return value


def validate_budgets(protocol):
    """No unlimited/default token ceiling is supplied for a real generation run."""
    budget = dict(protocol.get("budgets", {}))
    maxima = {"max_calls": 8, "max_rounds": 3, "max_tests": 3, "max_properties": 3,
              "max_processes": 60, "process_timeout_seconds": 30,
              "run_timeout_seconds": 1800, "final_repeats": 2}
    for key, ceiling in maxima.items():
        positive_int(budget.get(key), key, ceiling)
    if budget["final_repeats"] != 2:
        raise InvalidRun("Exactly two final fresh-process repetitions are required")
    for key in ("max_total_tokens", "max_input_tokens", "max_output_tokens",
                "max_reasoning_tokens", "max_context_bytes", "max_output_bytes"):
        positive_int(budget.get(key), key)
    if "max_context_tokens" in budget:
        positive_int(budget["max_context_tokens"], "max_context_tokens")
    if "max_cost_usd" in budget and (type(budget["max_cost_usd"]) not in (int, float)
                                      or budget["max_cost_usd"] <= 0):
        raise InvalidRun("max_cost_usd must be positive when configured")
    canonical(budget)
    positive_int(budget.get("max_processes_per_scenario", 1), "max_processes_per_scenario", 5)
    reserve = budget["max_tests"] * 3 * budget["final_repeats"] * budget.get("max_processes_per_scenario", 1)
    if budget["max_processes"] < reserve:
        raise InvalidRun("Process ceiling cannot reserve final repeats on original and both candidates")
    return budget


def requested_model_settings(protocol):
    """Normalize the two explicit protocol formats without guessing live settings."""
    raw = protocol.get("model")
    if isinstance(raw, str):
        model, effort = raw, protocol.get("reasoning_effort")
    elif isinstance(raw, dict):
        model, effort = raw.get("model"), raw.get("reasoning_effort")
        if "reasoning_effort" in protocol and protocol["reasoning_effort"] != effort:
            raise InvalidRun("Conflicting requested reasoning settings in protocol")
    else:
        raise InvalidRun("Protocol must explicitly specify requested model settings")
    if not isinstance(model, str) or not model.strip() or not isinstance(effort, str) or not effort.strip():
        raise InvalidRun("Protocol must explicitly specify model and reasoning_effort")
    return {"model": model, "reasoning_effort": effort}


def _public_context(case):
    raw = case.get("public_context", {})
    if not isinstance(raw.get("issue"), str) or not raw["issue"]:
        raise InvalidRun("Public issue snapshot required")
    result = {"issue": raw["issue"], "sources": [], "existing_tests": list(raw.get("existing_tests", []))}
    ids = {"issue"}
    for source in raw.get("sources", []):
        source_id = source.get("source_id", source.get("id"))
        _identifier(source_id, "public source_id")
        if source_id in ids or not isinstance(source.get("content"), str):
            raise InvalidRun("Duplicate source ID or missing source snapshot")
        path = source.get("path", source_id)
        if any(word in str(path).lower() for word in ("evaluator_only", "reserved_tests", "reference_repair")):
            raise InvalidRun("Hidden-input path in public context")
        ids.add(source_id)
        result["sources"].append({"source_id": source_id, "path": path, "content": source["content"]})
    if not all(isinstance(x, str) for x in result["existing_tests"]):
        raise InvalidRun("existing_tests must enumerate public test paths/nodes")
    return result


def _sources(public):
    return {"issue": public["issue"], **{s["source_id"]: s["content"] for s in public["sources"]}}


def _numbered_public_context(public):
    """Render one copy for models; preserve raw snapshots separately for validation."""
    def numbered(value):
        return "\n".join(f"{number}: {line}" for number, line in enumerate(value.splitlines(), 1))
    return {**copy.deepcopy(public), "issue": numbered(public["issue"]),
        "sources": [{**source, "content": numbered(source["content"])} for source in public["sources"]],
        "source_line_format": "Each issue/content line is prefixed with its 1-based source-relative line number and ': '. "
            "Cite these numbers; quote the original text without the displayed number prefix. "
            "The issue uses source_id='issue'; other sources use their declared source_id."}


def _candidate_context_projection(candidates):
    """Share identical mapped units; preserve conflicting same-ID versions exactly."""
    table, projected, references = {}, [], []
    for candidate in candidates:
        item = copy.deepcopy(candidate)
        if isinstance(item.get("changed_functions"), list):
            units = item.pop("changed_functions")
            item["changed_function_refs"] = []
            for unit in units:
                if not isinstance(unit, dict) or not isinstance(unit.get("unit_id"), str):
                    # Unsupported structures remain inline rather than disappearing.
                    item["changed_function_refs"].append({"inline_unit": unit})
                    continue
                key = unit["unit_id"] + ":sha256:" + digest(unit)
                table.setdefault(key, {"projection_id": key, "unit": unit})
                item["changed_function_refs"].append({"projection_id": key})
                references.append({"candidate_id": candidate["candidate_id"], "unit_id": unit["unit_id"],
                                   "projection_id": key})
        projected.append(item)
    shared = list(table.values())
    restored = []
    for candidate in projected:
        item = copy.deepcopy(candidate)
        if "changed_function_refs" in item:
            item["changed_functions"] = [table[ref["projection_id"]]["unit"] if "projection_id" in ref
                                         else ref["inline_unit"] for ref in item.pop("changed_function_refs")]
        restored.append(item)
    if canonical(restored) != canonical(candidates):
        raise InvalidRun("Candidate context projection did not preserve supplied units")
    payload = {"candidates": projected, "shared_changed_functions": shared,
        "candidate_context_format": "changed_function_refs resolve by projection_id into shared_changed_functions. "
            "Each shared unit retains all supplied candidate alternatives; raw patches and hunks remain unchanged."}
    audit = {"procedure": "share-identical-unit-id-and-content-v1", "reconstruction_verified": True,
        "raw_candidates_sha256": digest(candidates), "projected_context_sha256": digest(payload),
        "raw_candidate_bytes": len(canonical(candidates).encode()),
        "projected_candidate_bytes": len(canonical(payload).encode()),
        "unit_reference_count": len(references), "shared_unit_count": len(shared), "unit_references": references,
        "preserved_hunk_ids": [h.get("hunk_id", h.get("id")) if isinstance(h, dict) else h
            for candidate in candidates for h in candidate.get("hunks", [])]}
    return payload, audit


def _analysis_candidate_sources(candidates, public_sources):
    """Exact supplied hunk snippets, with file-relative line offsets, for analysis only."""
    registry, rendered = {}, []
    for candidate in candidates:
        for hunk in candidate.get("hunks", []):
            if not isinstance(hunk, dict) or not isinstance(hunk.get("hunk_id"), str):
                continue
            for side in ("new", "old"):
                rows = [row for row in hunk.get("lines", []) if isinstance(row, dict) and
                        type(row.get(side + "_line")) is int and isinstance(row.get("text"), str)]
                if not rows:
                    continue
                numbers = [row[side + "_line"] for row in rows]
                if numbers != list(range(numbers[0], numbers[0] + len(rows))) or numbers[0] < 1:
                    continue  # An unresolved/noncontiguous hunk remains visible in raw candidate context.
                source_id = hunk["hunk_id"] + (":old" if side == "old" else "")
                source = "\n".join(row["text"] for row in rows) + "\n"
                entry = {"text": source, "line_offset": numbers[0] - 1, "source_id": source_id,
                    "candidate_id": candidate["candidate_id"], "hunk_id": hunk["hunk_id"],
                    "path": hunk.get(side + "_path"), "side": side, "source_sha256": source_hash(source)}
                if source_id in public_sources or (source_id in registry and registry[source_id] != entry):
                    raise InvalidRun("Candidate evidence source ID collision")
                if source_id in registry:
                    continue
                registry[source_id] = entry
                rendered.append({key: entry[key] for key in ("source_id", "candidate_id", "hunk_id", "path", "side")})
                rendered[-1]["content"] = "\n".join(f"{number}: {row['text']}" for number, row in zip(numbers, rows))
    return registry, rendered


def _citations(citations, sources):
    for citation in citations:
        start, end = citation["start_line"], citation["end_line"]
        text = sources.get(citation["source_id"])
        if text is None or type(start) is not int or type(end) is not int or start < 1 or end < start:
            raise InvalidRun("Unresolvable evidence source/span")
        lines = text.splitlines(keepends=True)
        if end > len(lines) or citation["quote"] not in "".join(lines[start - 1:end]):
            raise InvalidRun("Evidence quotation does not match frozen source span")


def validate_test(test, sources):
    """Check declarations, not whether their semantic claims are true."""
    validate(test, schemas.TEST)
    _identifier(test["test_id"], "test_id")
    try:
        tree = ast.parse(test["source"])
    except SyntaxError as error:
        raise InvalidRun("Generated source does not parse: " + str(error)) from error
    functions = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                 and n.name.startswith("test")]
    if len(functions) != 1 or functions[0].name != "test_scenario" or isinstance(functions[0], ast.AsyncFunctionDef):
        raise InvalidRun("Source must define exactly one synchronous test_scenario")
    function = functions[0]
    if (len(function.args.args) != 1 or function.args.args[0].arg != "observe" or
            function.args.vararg or function.args.kwarg or function.args.kwonlyargs or function.args.defaults):
        raise InvalidRun("test_scenario must take exactly observe")
    if any(isinstance(n, ast.Assert) for n in ast.walk(tree)):
        raise InvalidRun("Properties must use declared observations; raw assert statements are unsupported")
    targets = set()
    for target in test["trace_targets"]:
        _identifier(target["target_id"], "target_id")
        path = PurePosixPath(target["path"])
        if path.is_absolute() or ".." in path.parts or not path.parts:
            raise InvalidRun("Trace targets must use repository-relative paths")
        if target["target_id"] in targets or any(type(n) is not int or n < 1 for n in target["lines"]):
            raise InvalidRun("Duplicate trace target or invalid trace line")
        targets.add(target["target_id"])
    properties = set()
    for prop in test["properties"]:
        _identifier(prop["property_id"], "property_id")
        if prop["property_id"] in properties or not set(prop["target_ids"]) <= targets:
            raise InvalidRun("Duplicate property or unresolved trace target")
        properties.add(prop["property_id"])
        _citations(prop["evidence"], sources)
    return test


class GenerationEngine:
    def __init__(self, case, protocol, condition, repetition, provider, executor, output):
        if condition not in ("B0", "B1", "B2", "P"):
            raise InvalidRun("Unknown comparison condition")
        self.case, self.protocol, self.condition = copy.deepcopy(case), copy.deepcopy(protocol), condition
        self.repetition = positive_int(repetition, "repetition")
        self.budget = validate_budgets(protocol)
        self.public = _public_context(case)
        self.sources = _sources(self.public)
        self.model_public = _numbered_public_context(self.public)
        self.order = list(case.get("candidate_order", []))
        if len(self.order) != 2 or len(set(self.order)) != 2:
            raise InvalidRun("Exactly two frozen anonymous candidates required")
        for item in self.order:
            _identifier(item, "candidate_id")
        candidates = case.get("candidates", [])
        if len(candidates) != 2 or {c.get("candidate_id") for c in candidates} != set(self.order):
            raise InvalidRun("Candidate context/order mismatch")
        by_candidate = {candidate["candidate_id"]: candidate for candidate in candidates}
        self.candidates = [{key: by_candidate[candidate_id][key]
                            for key in ("candidate_id", "patch", "changed_functions", "hunks")
                            if key in by_candidate[candidate_id]} for candidate_id in self.order]
        self.candidate_context, self.context_projection = _candidate_context_projection(self.candidates)
        self.analysis_sources, self.analysis_evidence = (_analysis_candidate_sources(self.candidates, self.sources)
                                                        if self.condition == "P" else ({}, []))
        self.context_projection["analysis_evidence_sources"] = [{key: entry[key] for key in
            ("source_id", "candidate_id", "hunk_id", "path", "side", "line_offset", "source_sha256")}
            for entry in self.analysis_sources.values()]
        self.issue_id = _identifier(case.get("issue_id"), "issue_id")
        self.run_id = _identifier(case.get("run_id", f"{self.issue_id}.{condition}.r{repetition}"), "run_id")
        self.provider, self.executor = provider, executor
        self.output = Path(output)
        self.output.mkdir(parents=True, exist_ok=False)
        self.started_at, self.started = now(), time.monotonic()
        self.calls = self.processes = self.rounds = self.sequence = 0
        self.tests, self.reviews, self.executions = [], [], []
        self.final_tests, self.stops, self.violations = [], [], []
        self.suite_changes = []
        self.citation_resolutions = []
        self.contrasts, self.plans = [], []
        self.suite_frozen_at = None
        self.status = "running"
        self._accounting_previous = None
        for filename in ("contrasts.jsonl", "plans.jsonl", "reviews.jsonl", "raw_runs.jsonl", "usage.jsonl",
                         "model_calls.jsonl", "events.jsonl", "test_versions.jsonl", "suite_changes.jsonl",
                         "citation_resolutions.jsonl"):
            (self.output / filename).touch(exist_ok=False)
        (self.output / "generated_tests").mkdir()
        (self.output / "prompts_and_model_settings").mkdir()
        write_json(self.output / "inputs.json", {"public_context": self.public, "candidates": self.candidates,
                   "candidate_order": self.order, "order_seed": case.get("order_seed"),
                   "protocol_sha256": digest(protocol), "case_snapshot_sha256": digest(case)})
        write_json(self.output / "context_projection.json", self.context_projection)

    def record(self, filename, kind, values, producer="script"):
        if producer == "model" and self.provider is not None:
            try:
                if self.provider.accounting().get("accounting_kind") == "synthetic":
                    producer = "script"
                    values = {**values, "simulated_role": "synthetic_model_adapter"}
            except Exception:
                pass
        self.sequence += 1
        record = {**values, "id": f"{self.run_id}.{kind}.{self.sequence:04d}", "record_type": kind,
                  "issue_id": self.issue_id, "condition": self.condition, "repetition": self.repetition,
                  "run_id": self.run_id, "producer": producer, "timestamp": now()}
        with (self.output / filename).open("a", encoding="utf-8") as stream:
            stream.write(canonical(record) + "\n")
        return record

    def _time(self):
        if time.monotonic() - self.started >= self.budget["run_timeout_seconds"]:
            raise BudgetStop("Run wall-time ceiling reached")

    def _accounting(self):
        if self.provider is None:
            return {"calls": 0, "reported_tokens": 0, "reported_cost_usd": 0,
                    "accounting_kind": "no_generation", "usage_complete": True}
        value = self.provider.accounting()
        if not isinstance(value, dict):
            raise InvalidRun("Provider accounting missing")
        canonical(value)
        return value

    def _validate_accounting(self, value):
        if value.get("calls") != self.calls or value.get("usage_complete") is not True:
            raise InvalidRun("Missing/nonmatching model-call usage accounting")
        synthetic = value.get("accounting_kind") == "synthetic"
        if not synthetic:
            requested = requested_model_settings(self.protocol)
            if value.get("model") != requested["model"]:
                raise InvalidRun("Actual provider model differs from requested model")
            if value.get("reasoning_effort") != requested["reasoning_effort"]:
                raise InvalidRun("Actual reasoning setting differs from requested setting")
            if value.get("isolation_verified") is not True:
                raise InvalidRun("Model adapter read isolation has not been verified")
        for field, ceiling in (("reported_tokens", "max_total_tokens"), ("input_tokens", "max_input_tokens"),
                               ("output_tokens", "max_output_tokens"), ("reasoning_tokens", "max_reasoning_tokens")):
            actual = value.get(field)
            if actual is None and field == "reasoning_tokens" and value.get("reasoning_included_in_output") is True:
                # Conservatively charge all output against the reasoning ceiling.
                actual = value.get("output_tokens")
            if type(actual) is not int or actual < 0:
                raise InvalidRun("Unaccounted token category: " + field)
            if actual > self.budget[ceiling]:
                raise InvalidRun("Reported token ceiling exceeded: " + field)
            if self._accounting_previous and actual < self._accounting_previous.get(field, 0):
                raise InvalidRun("Provider cumulative accounting decreased")
        if "max_cost_usd" in self.budget:
            cost = value.get("reported_cost_usd")
            if type(cost) not in (int, float) or cost < 0:
                raise InvalidRun("Configured cost ceiling has no provider cost accounting")
            if cost > self.budget["max_cost_usd"]:
                raise InvalidRun("Reported cost ceiling exceeded")
        self._accounting_previous = {k: (v if isinstance(v, int) else 0) for k, v in value.items()}

    def call(self, phase, content, schema, prompt_name=None):
        self._time()
        if self.calls >= self.budget["max_calls"]:
            raise BudgetStop("Model-request ceiling reached")
        if self.provider is None:
            raise InvalidRun("Generation condition has no model provider")
        current = self._accounting()
        self._validate_accounting(current)
        if current["reported_tokens"] >= self.budget["max_total_tokens"]:
            raise BudgetStop("Aggregate token budget exhausted")
        if any(current[field] >= self.budget[ceiling] for field, ceiling in
               (("input_tokens", "max_input_tokens"), ("output_tokens", "max_output_tokens"))):
            raise BudgetStop("Aggregate input/output token budget exhausted")
        prompt_name = prompt_name or phase
        instructions = (Path(__file__).parent / "prompts" / (prompt_name + ".txt")).read_text()
        payload = {"instructions": instructions, "input": content, "fresh_context_required": True,
                   "limits": self.budget, "remaining_tokens": self.budget["max_total_tokens"] - current["reported_tokens"],
                   "remaining_input_tokens": self.budget["max_input_tokens"] - current["input_tokens"],
                   "remaining_output_tokens": self.budget["max_output_tokens"] - current["output_tokens"],
                   "remaining_run_seconds": max(0, self.budget["run_timeout_seconds"] - (time.monotonic() - self.started))}
        request = {"phase": phase, "payload": payload, "response_schema": schema}
        if len(canonical(request).encode()) > self.budget["max_context_bytes"]:
            raise BudgetStop("Context byte ceiling reached; context was not silently truncated")
        self.calls += 1
        call_id = f"{self.run_id}.call{self.calls:02d}"
        directory = self.output / "prompts_and_model_settings" / f"{self.calls:02d}-{phase}"
        directory.mkdir()
        write_json(directory / "request.json", request)
        started_at, started = now(), time.monotonic()
        output, error = None, None
        try:
            output = self.provider.request(phase, payload, schema)
            # Save even rejected output exactly as exposed by the provider.
            write_json(directory / "response.json", output)
            if len(canonical(output).encode()) > self.budget["max_output_bytes"]:
                raise InvalidRun("Model response byte ceiling exceeded")
            validate(output, schema)
            accounting = self._accounting()
            self._validate_accounting(accounting)
            if ("max_context_tokens" in self.budget and
                    accounting["input_tokens"] - current["input_tokens"] > self.budget["max_context_tokens"]):
                raise InvalidRun("Reported per-request context-token ceiling exceeded")
            return output
        except BaseException as exc:
            error = f"{type(exc).__name__}: {exc}"
            raise InvalidRun(error) from exc
        finally:
            try:
                accounting = self._accounting()
            except Exception as exc:
                accounting = {"usage_complete": False, "accounting_error": str(exc)}
            usage = self.record("usage.jsonl", "usage", {"call_id": call_id, "phase": phase,
                "cumulative": accounting, "elapsed_seconds": time.monotonic() - started,
                "started_at": started_at, "ended_at": now(), "error": error}, producer="provider")
            self.record("model_calls.jsonl", "model_call", {"call_id": call_id, "phase": phase,
                "request_path": str((directory / "request.json").relative_to(self.output)),
                "response_path": str((directory / "response.json").relative_to(self.output)) if output is not None else None,
                "request_sha256": digest(request), "response_sha256": digest(output) if output is not None else None,
                "usage_id": usage["id"], "status": "error" if error else "complete", "error": error,
                "fresh_context_required": True}, producer="provider")

    def _context(self):
        content = {"public_context": self.model_public, "generation_limits": {
            key: self.budget[key] for key in ("max_tests", "max_properties", "max_rounds", "final_repeats")}}
        if self.condition in ("P", "B2"):
            content.update(self.candidate_context)
        return content

    def _resolve_citations(self, citations, location, candidate_sources=None):
        """Align only unique verbatim quotes inside their already-declared allowed source.

        Raw model responses were saved by call() before this alignment. This does
        not approve a scenario or expectation; independent admission still follows.
        """
        allowed_sources = {**self.sources, **{key: row["text"] for key, row in (candidate_sources or {}).items()}}
        for index, citation in enumerate(citations):
            candidate_source = (candidate_sources or {}).get(citation["source_id"])
            line_offset = candidate_source["line_offset"] if candidate_source else 0
            local_citation = {**citation, "start_line": citation["start_line"] - line_offset,
                              "end_line": citation["end_line"] - line_offset}
            try:
                _citations([local_citation], allowed_sources)
                continue
            except InvalidRun:
                pass
            source = allowed_sources.get(citation["source_id"])
            quote = citation["quote"]
            if source is None or not isinstance(quote, str) or not quote:
                raise InvalidRun("Unresolvable evidence source or empty quotation")
            offset = source.find(quote)
            if offset < 0:
                raise InvalidRun("Evidence quotation does not match frozen source; mechanical alignment refused")
            if source.find(quote, offset + 1) >= 0:
                raise InvalidRun("Evidence quotation is ambiguous in declared frozen source; mechanical alignment refused")
            boundaries, total = [], 0
            for line in source.splitlines(keepends=True):
                total += len(line)
                boundaries.append(total)
            start = next(number for number, boundary in enumerate(boundaries, 1) if offset < boundary)
            last = offset + len(quote) - 1
            end = next(number for number, boundary in enumerate(boundaries, 1) if last < boundary)
            aligned = {**citation, "start_line": start, "end_line": end}
            _citations([aligned], allowed_sources)
            start, end = start + line_offset, end + line_offset
            record = self.record("citation_resolutions.jsonl", "citation_resolution", {
                "model_call_id": f"{self.run_id}.call{self.calls:02d}", "location": f"{location}[{index}]",
                "source_id": citation["source_id"], "source_sha256": source_hash(source), "quote": quote,
                "source_scope": "candidate_hunk_analysis_only" if candidate_source else "independent_public_source",
                "requested_span": {"start_line": citation["start_line"], "end_line": citation["end_line"]},
                "resolved_span": {"start_line": start, "end_line": end}, "quote_occurrences": 1,
                "reason": "Unique verbatim quote aligned within the same declared frozen allowed source",
                "semantic_approval": False})
            self.citation_resolutions.append(record)
            citation.update({"start_line": start, "end_line": end})

    def analyze_and_plan(self):
        known_hunks = {h.get("hunk_id", h.get("id")) if isinstance(h, dict) else h
                       for c in self.candidates for h in c.get("hunks", [])}
        known_hunks.discard(None)
        if any(not isinstance(h, str) or not h for h in known_hunks):
            raise InvalidRun("Candidate hunk IDs must be nonempty strings")
        analysis_schema = copy.deepcopy(schemas.ANALYSIS)
        hunk_fields = [analysis_schema["properties"]["unmapped_hunks"],
            analysis_schema["properties"]["contrasts"]["items"]["properties"]["mapped_hunks_and_symbols"]]
        for field in hunk_fields:
            if known_hunks:
                field["items"] = {"type": "string", "enum": sorted(known_hunks)}
            else:
                field["maxItems"] = 0
        response = self.call("analyze", {**self._context(), "candidate_evidence_sources": self.analysis_evidence,
            "known_hunk_ids": sorted(known_hunks),
            "candidate_evidence_policy": "Only this analysis may cite supplied candidate hunk source IDs using displayed "
                "file-relative line numbers. These show implementation differences, never correctness. "
                "Plans, test expectations, and reviews must cite independent public issue/original sources. "
                "Unregistered/unresolved hunks remain in candidate context and must still be accounted for."}, analysis_schema)
        ids = set()
        candidate_ids = set(self.order)
        for item in response["contrasts"]:
            _identifier(item["contrast_id"], "contrast_id")
            if item["contrast_id"] in ids:
                raise InvalidRun("Duplicate contrast ID")
            ids.add(item["contrast_id"])
            self._resolve_citations(item["evidence_source_and_span"], f"contrasts.{item['contrast_id']}.evidence_source_and_span",
                                    candidate_sources=self.analysis_sources)
            for field in ("candidate_alternatives", "predicted_effect_per_candidate"):
                if {x["candidate_id"] for x in item[field]} != candidate_ids:
                    raise InvalidRun("Contrast candidate coverage mismatch")
            self.contrasts.append(self.record("contrasts.jsonl", "contrast", item, "model"))
        accounted = set(response["unmapped_hunks"]) | {h for c in self.contrasts for h in c["mapped_hunks_and_symbols"]}
        if not known_hunks <= accounted:
            raise InvalidRun("Analysis silently omitted candidate patch hunks: " + ", ".join(sorted(known_hunks - accounted)))
        self.record("events.jsonl", "analysis_limitations", {"unmapped_hunks": response["unmapped_hunks"],
                    "limitations": response["limitations"]}, "model")
        supported = [c for c in self.contrasts if c["relevance_status"] == "supported"]
        response = self.call("plan", {**self._context(), "contrasts": supported}, schemas.PLANNING)
        ids = set()
        for item in response["plans"]:
            if item["plan_id"] in ids or item["contrast_id"] not in {c["contrast_id"] for c in supported}:
                raise InvalidRun("Plan has duplicate ID or unsupported contrast")
            ids.add(_identifier(item["plan_id"], "plan_id"))
            self._resolve_citations(item["evidence"], f"plans.{item['plan_id']}.evidence")
            self.plans.append(self.record("plans.jsonl", "plan", item, "model"))

    def _versions(self, proposals, round_number):
        if len(proposals) > self.budget["max_tests"]:
            raise InvalidRun("Test-function ceiling exceeded")
        if sum(len(t["properties"]) for t in proposals) > self.budget["max_properties"]:
            raise InvalidRun("Independent-property ceiling exceeded")
        if len({t["test_id"] for t in proposals}) != len(proposals):
            raise InvalidRun("Duplicate proposed test ID")
        result = []
        for proposed in proposals:
            for prop in proposed["properties"]:
                self._resolve_citations(prop["evidence"], f"tests.{proposed['test_id']}.properties.{prop['property_id']}.evidence")
            validate_test({key: proposed[key] for key in schemas.TEST["properties"]}, self.sources)
            relation = {}
            if self.condition == "P":
                plan = next((p for p in self.plans if p["plan_id"] == proposed.get("plan_id")), None)
                if plan is None:
                    raise InvalidRun("Structured test must link to a supported plan")
                relation = {"plan_id": plan["plan_id"], "contrast_id": plan["contrast_id"]}
            prior = [t for t in self.tests if t["test_id"] == proposed["test_id"]]
            version_id = f"{self.run_id}.{proposed['test_id']}.v{len(prior) + 1}"
            sha = source_hash(proposed["source"])
            relative = f"generated_tests/{proposed['test_id']}.v{len(prior) + 1}.py"
            (self.output / relative).write_text(proposed["source"], encoding="utf-8")
            item = self.record("test_versions.jsonl", "test_version", {**proposed, **relation,
                "version_id": version_id, "test_version_id": version_id,
                "source_sha256": sha, "test_sha256": sha, "source_path": relative,
                "parent_version_id": prior[-1]["version_id"] if prior else None,
                "property_count": len(proposed["properties"]), "round": round_number,
                "required_versions": ["original", *self.order]}, "model")
            result.append(item)
            self.tests.append(item)
        return result

    def _review(self, versions):
        # Do not give the reviewer plans, contrasts, prior reviews or any outcomes.
        visible = [{key: test[key] for key in ("test_version_id", "scenario_description", "source",
                   "properties", "trace_targets")} for test in versions]
        review_input = {"public_context": self.model_public, "tests": visible}
        serialized = canonical(review_input)
        for candidate in self.order:
            if len(candidate) >= 6 and candidate in serialized:
                raise InvalidRun("Candidate identity leaked into blind review packet")
        response = self.call("review", review_input, schemas.REVIEWS)
        by_version = {v["test_version_id"]: v for v in versions}
        if (len(response["reviews"]) != len(versions) or
                {r["test_version_id"] for r in response["reviews"]} != set(by_version)):
            raise InvalidRun("Review batch does not cover each exact test version once")
        admitted = []
        for review in response["reviews"]:
            self._resolve_citations(review["evidence"], f"reviews.{review['test_version_id']}.evidence")
            gates = ("supported_scenario", "relevant_requirement", "supported_expectation",
                     "observation_checks_requirement", "implementation_independent", "property_accounting_complete")
            if review["verdict"] == "admit" and not all(review[k] is True for k in gates):
                raise InvalidRun("Admission contradicts required review checks")
            test = by_version[review["test_version_id"]]
            frozen_at = now()
            record = self.record("reviews.jsonl", "review", {**review, "test_sha256": test["test_sha256"],
                "frozen_at": frozen_at, "review_id": f"{test['test_version_id']}.review"}, "model")
            self.reviews.append(record)
            if review["verdict"] == "admit":
                admitted.append({**test, "review_id": record["review_id"], "reviewed_at": frozen_at,
                                 "supported_expectation": True})
        return admitted

    def _validate_suite_changes(self, changes, proposals):
        """Omission, reused test IDs and a legacy `replace` label never retire tests."""
        active = {t["test_version_id"]: t for t in self.final_tests}
        proposed_ids = {t["test_id"] for t in proposals}
        seen = set()
        for change in changes:
            version = change["test_version_id"]
            if version not in active or version in seen:
                raise InvalidRun("Suite change must name one distinct active reviewed test version")
            seen.add(version)
            if not change["reason"].strip():
                raise InvalidRun("Suite change requires an explicit reason")
            self._resolve_citations(change["evidence"], f"suite_changes.{change['test_version_id']}.evidence")
            replacement = change["replacement_test_id"]
            if change["action"] == "supersede":
                if replacement not in proposed_ids:
                    raise InvalidRun("Supersession must name a proposed replacement test")
            elif replacement is not None or change["reason_code"] == "improved_scenario":
                raise InvalidRun("Removal cannot name a replacement or claim an unprovided improved scenario")

    def _update_suite(self, admitted, changes, round_number):
        """Commit a bounded suite atomically; rejected replacements preserve prior tests.

        Retention does not depend on candidate outcomes, so B1 uses the same rule
        without receiving candidate feedback. Explicit retirements remain auditable.
        """
        previous = list(self.final_tests)
        admitted_by_id = {t["test_id"]: t for t in admitted}
        retired = set()
        decisions = []
        for change in changes:
            replacement = admitted_by_id.get(change["replacement_test_id"])
            applied = change["action"] == "remove" or replacement is not None
            if applied:
                retired.add(change["test_version_id"])
            probe_rows = [r for r in self.executions if r["stage"] == "probe" and
                          r["test_version_id"] == change["test_version_id"]]
            decisions.append({**change, "applied": applied,
                "replacement_test_version_id": replacement["test_version_id"] if replacement else None,
                "replacement_review_id": replacement["review_id"] if replacement else None,
                "prior_probe_execution_ids": [r["id"] for r in probe_rows],
                "application_reason": ("explicit_removal_with_recorded_reason" if change["action"] == "remove" else
                    "replacement_admitted_after_fresh_review") if applied else
                    "replacement_not_admitted_prior_test_retained"})
        proposed = [t for t in previous if t["test_version_id"] not in retired] + admitted
        within_budget = (len(proposed) <= self.budget["max_tests"] and
                         sum(len(t["properties"]) for t in proposed) <= self.budget["max_properties"])
        if not within_budget:
            for decision in decisions:
                decision.update({"applied": False,
                    "application_reason": "atomic_update_exceeds_suite_budget_prior_suite_retained"})
            proposed = previous
        change_ids = []
        for decision in decisions:
            record = self.record("suite_changes.jsonl", "suite_change", {**decision, "round": round_number,
                "rationale_assessment": "Model-proposed reason retained for audit; not independent proof of validity"})
            self.suite_changes.append(record)
            change_ids.append(record["id"])
        after_ids = {t["test_version_id"] for t in proposed}
        self.record("events.jsonl", "suite_update", {"round": round_number,
            "applied": within_budget, "change_record_ids": change_ids,
            "before_test_version_ids": [t["test_version_id"] for t in previous],
            "after_test_version_ids": [t["test_version_id"] for t in proposed],
            "retained_test_version_ids": [t["test_version_id"] for t in previous if t["test_version_id"] in after_ids],
            "added_test_version_ids": [t["test_version_id"] for t in admitted if t["test_version_id"] in after_ids],
            "reason": "Unmentioned reviewed tests retained; only explicit validated changes may retire them" if within_budget
                else "Atomic update exceeds final suite function/property budget; prior suite retained"})
        self.final_tests = proposed
        return within_budget

    def _active_suite_context(self):
        # Version/review IDs identify retained evidence without leaking candidate outcomes.
        return [{**{key: test[key] for key in schemas.TEST["properties"]},
                 "test_version_id": test["test_version_id"], "review_id": test["review_id"],
                 **({"plan_id": test["plan_id"]} if self.condition == "P" else {})}
                for test in self.final_tests]

    def _execute(self, tests, versions, repeats, stage):
        per_scenario = self.budget.get("max_processes_per_scenario", 1)
        count = len(tests) * len(versions) * repeats * per_scenario
        reserve = self.budget["max_tests"] * 3 * self.budget["final_repeats"] * per_scenario if stage != "final" else 0
        if self.processes + count + reserve > self.budget["max_processes"]:
            raise BudgetStop("Exploration stopped to reserve two final repetitions per code version")
        result = []
        for test in tests:
            if source_hash(test["source"]) != test["test_sha256"]:
                raise InvalidRun("Reviewed source was mutated before execution")
            for version in versions:
                for repeat in range(1, repeats + 1):
                    self._time()
                    started_at = now()
                    self.processes += 1
                    try:
                        raw = self.executor(copy.deepcopy(test), version, repeat, stage)
                    except Exception as error:
                        raw = {"status": "unknown", "valid": False, "reach_verified": False,
                               "observation_verified": False, "error": f"{type(error).__name__}: {error}",
                               "process_count": per_scenario, "process_accounting": "conservative upper bound after executor exception"}
                    processes = raw.get("process_count", 1) if isinstance(raw, dict) else None
                    if type(processes) is not int or not 1 <= processes <= per_scenario:
                        raise InvalidRun("Executor process accounting exceeds the declared per-scenario ceiling")
                    self.processes += processes - 1
                    canonical(raw)
                    if raw.get("status") not in ("pass", "fail", "unknown"):
                        raise InvalidRun("Executor returned unknown status vocabulary")
                    if raw["status"] in ("pass", "fail") and not all(raw.get(k) is True for k in
                            ("valid", "reach_verified", "observation_verified")):
                        # Never promote missing observations or invalid harness runs.
                        raw = {**raw, "reported_status": raw["status"], "status": "unknown",
                               "classification_reason": "Required execution evidence incomplete"}
                    if raw["status"] == "fail" and raw.get("supported_expectation", True) is not True:
                        raw = {**raw, "reported_status": "fail", "status": "unknown",
                               "classification_reason": "Failure has no supported expectation"}
                    # Linkage cannot be overridden by untrusted executor output.
                    record = self.record("raw_runs.jsonl", "execution", {**raw,
                        "executor_record_id": raw.get("id"),
                        "test_version_id": test["test_version_id"], "test_sha256": test["test_sha256"],
                        "candidate_id": version, "repeat": repeat, "stage": stage,
                        "process_count": processes, "started_at": started_at, "ended_at": now(),
                        "supported_expectation": raw.get("supported_expectation", True),
                        "review_id": test["review_id"], "review_frozen_at": test["reviewed_at"],
                        "suite_frozen_at": self.suite_frozen_at})
                    self.executions.append(record)
                    result.append(record)
                    self._time()
        return result

    def _feedback(self, records):
        # Executor logs can include code paths. Supply only bounded observation evidence.
        keys = ("test_version_id", "candidate_id", "status", "valid", "reach_verified", "observation_verified",
                "observations", "trace_events", "trace", "operation_counts", "capture_scope", "trace_truncated",
                "function_call_counts", "function_targets_reached", "operation_targets_reached",
                "all_targets_reached", "all_properties_observed", "kind", "execution_support_summary",
                "error", "classification_reason", "exception", "timeout")
        feedback = []
        for record in records:
            if self.condition == "B1" and record["candidate_id"] != "original":
                continue
            item = {key: record[key] for key in keys if key in record}
            if "target_mappings" in record:
                item["target_mappings"] = [{**{key: mapping[key] for key in
                    ("target_id", "path", "symbol", "original_lines", "resolved_lines", "mapping_status",
                     "mapping_error", "function_span") if key in mapping},
                    "mapping_methods": sorted({row["method"] for row in mapping.get("statement_mappings", [])
                                               if "method" in row})}
                    for mapping in record["target_mappings"]]
            if "exception_attribution" in record:
                attribution = record["exception_attribution"]
                item["exception_attribution"] = {key: attribution[key] for key in
                    ("eligible_exception_class", "target_ids", "required_success_properties") if key in attribution}
                item["exception_attribution"]["bindings"] = [{key: binding[key] for key in
                    ("target_id", "path", "line", "mapping_status", "project_frames_only_after_target")
                    if key in binding} for binding in attribution.get("bindings", [])]
            feedback.append(item)
        # call() enforces the same total context ceiling after this compact evidence projection.
        return feedback

    def run(self):
        try:
            if self.condition == "B0":
                self.status = "complete"
                self.suite_frozen_at = now()
                self.stops.append("Existing-tests baseline; frozen-order selection with no generation")
                return self._finish()
            if self.condition == "P":
                self.analyze_and_plan()
            content = self._context()
            if self.condition == "P":
                content.update({"contrasts": self.contrasts, "plans": self.plans})
            for round_number in range(1, self.budget["max_rounds"] + 1):
                # Always reserve a review call before requesting executable proposals.
                if self.calls + 2 > self.budget["max_calls"]:
                    self.stops.append("Insufficient model requests for generation plus fresh review")
                    break
                phase = "generate" if round_number == 1 else "refine"
                prompt = "refine_P" if phase == "refine" and self.condition == "P" else "generate_" + self.condition
                response = self.call(phase, content,
                                     schemas.STRUCTURED_GENERATION if self.condition == "P" else schemas.GENERATION, prompt)
                self.rounds = round_number
                self.record("events.jsonl", "generation_decision", {"round": round_number,
                            "decision": response["decision"], "reason": response["reason"]}, "model")
                if response["decision"] == "stop":
                    if response["tests"] or response["suite_changes"]:
                        raise InvalidRun("Stop decision must not propose tests or suite changes")
                    self.stops.append(response["reason"])
                    break
                self._validate_suite_changes(response["suite_changes"], response["tests"])
                versions = self._versions(response["tests"], round_number)
                admitted = self._review(versions) if versions else []
                if not self._update_suite(admitted, response["suite_changes"], round_number):
                    self.stops.append("Refinement exceeds suite budget; retained prior reviewed suite for final repetitions")
                    break
                if not versions and not response["suite_changes"]:
                    self.stops.append("Model proposed no additions or explicit changes; retained prior reviewed suite")
                    break
                if round_number == self.budget["max_rounds"]:
                    self.stops.append("Generation-round ceiling reached")
                    break
                probe_versions = ["original"] if self.condition == "B1" else ["original", *self.order]
                try:
                    results = self._execute(admitted, probe_versions, 1, "probe")
                except BudgetStop as stop:
                    self.stops.append(str(stop))
                    break
                content = {**self._context(), "prior_tests": [{key: t[key] for key in schemas.TEST["properties"]}
                           for t in versions], "review_decisions": [{key: r[key] for key in schemas.REVIEW["properties"]}
                           for r in self.reviews if r["test_version_id"] in {t["test_version_id"] for t in versions}],
                           "active_reviewed_suite": self._active_suite_context(),
                           "suite_capacity": {"tests_used": len(self.final_tests),
                               "properties_used": sum(len(t["properties"]) for t in self.final_tests),
                               "max_tests": self.budget["max_tests"], "max_properties": self.budget["max_properties"]},
                           "execution_feedback": self._feedback(results), "revision_round": round_number + 1}
                if self.condition == "P":
                    content.update({"contrasts": self.contrasts, "plans": self.plans})
            self.suite_frozen_at = now()
            self.record("events.jsonl", "suite_freeze", {"frozen_at": self.suite_frozen_at,
                        "tests": [{"test_version_id": t["test_version_id"], "test_sha256": t["test_sha256"]}
                                  for t in self.final_tests]})
            self._execute(self.final_tests, ["original", *self.order], self.budget["final_repeats"], "final")
            self.status = "complete"
        except BudgetStop as error:
            self.status = "budget_exhausted"
            self.stops.append(str(error))
        except BaseException as error:
            self.status = "invalid"
            self.violations.append(f"{type(error).__name__}: {error}")
            self.record("events.jsonl", "invalid_run", {"reason": self.violations[-1]})
        return self._finish()

    def _finish(self):
        try:
            accounting = self._accounting()
        except Exception as error:
            accounting = {"usage_complete": False, "error": str(error)}
        stable_tests = []
        for test in self.final_tests:
            complete = True
            for version in ["original", *self.order]:
                rows = [r for r in self.executions if r["stage"] == "final" and
                        r["test_version_id"] == test["test_version_id"] and r["candidate_id"] == version]
                complete = complete and (len(rows) == self.budget["final_repeats"] and
                    {r["repeat"] for r in rows} == set(range(1, self.budget["final_repeats"] + 1)) and
                    len({r["status"] for r in rows}) == 1 and
                    all(r["status"] in ("pass", "fail") and all(r.get(k) is True for k in
                        ("valid", "reach_verified", "observation_verified", "supported_expectation")) for r in rows))
            if complete:
                stable_tests.append(test["test_version_id"])
        result = {"run_id": self.run_id, "issue_id": self.issue_id, "condition": self.condition,
            "repetition": self.repetition, "producer": "script", "status": self.status,
            "started_at": self.started_at, "ended_at": now(), "elapsed_seconds": time.monotonic() - self.started,
            "candidate_order": self.order, "order_seed": self.case.get("order_seed"),
            "protocol_sha256": digest(self.protocol), "calls": self.calls, "rounds": self.rounds,
            "processes": self.processes, "budgets": self.budget, "usage": accounting,
            "final_tests": self.final_tests, "final_suite_frozen_at": self.suite_frozen_at,
            "no_admitted_tests": not bool(self.final_tests), "stable_final_test_ids": stable_tests,
            "no_valid_tests": not bool(stable_tests), "stop_reasons": self.stops,
            "invalid_run_reasons": self.violations, "total_versions": len(self.tests),
            "suite_change_ids": [r["id"] for r in self.suite_changes],
            "citation_resolution_ids": [r["id"] for r in self.citation_resolutions],
            "contrasts": len(self.contrasts), "plans": len(self.plans),
            "semantic_validity": "Online model admission only; independent audit required",
            "boundary": "Packet allowlists plus provider/executor isolation attestations; no universal leak proof"}
        write_json(self.output / "run.json", result)
        return result


def generate(case, protocol, condition, repetition, provider, executor, output):
    """Generate/freeze/execute one arm. Always preserves attempted-run records."""
    return GenerationEngine(case, protocol, condition, repetition, provider, executor, output).run()
