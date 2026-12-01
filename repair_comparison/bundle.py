"""Portable sanitized review bundles and offline consistency verification.

The verifier checks recorded claims. It neither executes tests nor validates
semantic oracles, author independence, or completeness of an operating-system
isolation boundary. Scientific incompleteness is distinct from file integrity.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import fnmatch
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import zipfile

from .reporting import LEDGERS, compute_metrics, generate_report, load_records, read_json, rid
from .selection import derive_selection, decision_digest

REQUIRED = ("protocol.json", "cases.jsonl", "candidate_manifest.json", "visible_test_manifest.json",
            "contrasts.jsonl", "plans.jsonl", "reviews.jsonl", "raw_runs.jsonl", "selections.jsonl",
            "usage.jsonl", "sealed_evaluation_manifest.json", "independent_evaluation.jsonl", "audit_labels.jsonl",
            "execution_manifest.json")
REQUIRED_DIRS = ("prompts_and_model_settings", "generated_tests", "audit_packets")
EXCLUDED_PARTS = {".git", "__pycache__", ".pytest_cache", "evaluator_only", ".aws", ".ssh", "node_modules", ".venv"}
SECRET_KEYS = re.compile(r"^(api_?key|access_?token|refresh_?token|password|secret|authorization|proxy[-_]authorization|proxy_auth|auth|cookie|set-cookie|private_key)$", re.I)
SECRET_TEXT = re.compile(r"(?i)(?P<prefix>\b(?:proxy[-_])?authorization[\"']?\s*[:=]\s*[\"']?)(?P<header>(?:bearer|basic)\s+[A-Za-z0-9._~+/=-]+)|(?P<api>\bsk-[A-Za-z0-9_-]{16,}\b)")
SYNTHETIC_FIELDS = {"authorization", "proxy-authorization", "proxy_authorization", "proxy_auth", "auth", "password", "username", "cookie", "set-cookie"}

ENV_ALLOWLIST = {"PYTHONHASHSEED", "PYTHONNOUSERSITE", "PYTHONDONTWRITEBYTECODE", "LANG", "LC_ALL", "TZ"}


def _now():
    return datetime.now(timezone.utc).isoformat()


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _canonical(value):
    return json.dumps(value, sort_keys=True, indent=2, allow_nan=False) + "\n"


def _timestamp(value):
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None: raise ValueError("timezone missing")
        return parsed
    except (ValueError, TypeError, AttributeError):
        return None


def _export_policy(source):
    policy = read_json(Path(source) / "export_policy.json", {"schema_version": 1, "synthetic_fixtures": []})
    if policy.get("schema_version") not in (1, 2): raise ValueError("Unsupported export policy")
    for fixture in policy.get("synthetic_fixtures", []):
        if not fixture.get("fixture_id") or not fixture.get("evidence") or not fixture.get("reason"):
            raise ValueError("Synthetic export exception needs fixture identity, evidence and reason")
        if not fixture.get("paths") or not fixture.get("values"):
            raise ValueError("Synthetic export exception needs explicit paths and values")
        for path in fixture["paths"]:
            if not isinstance(path, str) or Path(path).is_absolute() or ".." in Path(path).parts or path in ("*", "**", "**/*") or path.startswith("**/"):
                raise ValueError("Synthetic export paths must be scoped bundle-relative patterns")
        if any(not isinstance(v, str) or not v for v in fixture["values"]): raise ValueError("Synthetic exception values must be explicit nonempty strings")
        if fixture.get("kind") == "python_test_source":
            if policy["schema_version"] != 2:
                raise ValueError("Source fixture preservation requires export policy v2")
            hashes = fixture.get("sha256_by_path", {})
            if set(hashes) != set(fixture["paths"]):
                raise ValueError("Source fixture hashes must cover exactly the declared paths")
            for path in fixture["paths"]:
                relative = Path(path)
                if (any(character in path for character in "*?[") or "tests" not in relative.parts
                        or not relative.name.startswith("test_") or relative.suffix != ".py"):
                    raise ValueError("Source fixture exceptions require exact Python test paths")
                target = Path(source) / relative
                if target.is_symlink() or not target.is_file() or _digest(target.read_bytes()) != hashes[path]:
                    raise ValueError("Source fixture hash mismatch: " + path)
        elif fixture.get("kind") not in (None, "fixture_evidence"):
            raise ValueError("Unsupported synthetic fixture kind")
    return policy


def _synthetic_values(policy, path):
    return {value for fixture in policy.get("synthetic_fixtures", [])
            # Evidence/log exceptions must not silently become executable-source
            # exceptions through a broad path glob. Python source requires the
            # explicit, exact-hash v2 declaration validated above.
            if not path.endswith(".py") or fixture.get("kind") == "python_test_source"
            if any(fnmatch.fnmatchcase(path, pattern) for pattern in fixture["paths"])
            for value in fixture["values"]}


def _sanitize(value, redactions, location="", synthetic_values=frozenset()):
    if isinstance(value, dict):
        result = {}
        for key, val in value.items():
            loc = location + "/" + str(key)
            if SECRET_KEYS.fullmatch(str(key)):
                # Null/empty values document absence of authentication, not secrets.
                absent = val is None or val == "" or isinstance(val, bool)
                synthetic = str(key).lower() in SYNTHETIC_FIELDS and isinstance(val, str) and val in synthetic_values
                if absent or synthetic:
                    result[key] = val
                else:
                    result[key] = "[REDACTED]"
                    redactions.append({"location": loc, "reason": "credential_field", "interpretability": "credential value removed"})
            elif key in ("env", "environment_variables") and isinstance(val, dict):
                removed = sorted(set(val) - ENV_ALLOWLIST)
                result[key] = {k: _sanitize(v, redactions, loc + "/" + k, synthetic_values) for k, v in val.items() if k in ENV_ALLOWLIST}
                if removed: redactions.append({"location": loc, "reason": "environment_allowlist", "removed_keys": removed, "interpretability": "unapproved environment values omitted"})
            else:
                result[key] = _sanitize(val, redactions, loc, synthetic_values)
        return result
    if isinstance(value, list):
        return [_sanitize(v, redactions, location + "/" + str(i), synthetic_values) for i, v in enumerate(value)]
    if isinstance(value, str):
        changed = []
        def replacement(match):
            if match.group("header") in synthetic_values: return match.group(0)
            changed.append(True)
            return (match.group("prefix") or "") + "[REDACTED]"
        updated = SECRET_TEXT.sub(replacement, value)
        if changed: redactions.append({"location": location, "reason": "credential_pattern", "count": len(changed), "interpretability": "credential-like text removed; inspect whether expected-output evidence was affected"})
        return updated
    return value


@contextmanager
def _bundle_root(path):
    path = Path(path)
    if path.is_dir():
        yield path
        return
    with tempfile.TemporaryDirectory(prefix="verify-comparison-") as tmp:
        root = Path(tmp)
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
            if len({i.filename for i in infos}) != len(infos): raise ValueError("duplicate ZIP member")
            if sum(i.file_size for i in infos) > 512 * 1024 * 1024: raise ValueError("bundle exceeds 512 MiB verifier bound")
            for info in infos:
                member = Path(info.filename)
                if member.is_absolute() or ".." in member.parts or ((info.external_attr >> 16) & 0o170000) == 0o120000:
                    raise ValueError("unsafe ZIP member")
                if any(part in EXCLUDED_PARTS for part in member.parts): raise ValueError("forbidden ZIP member")
            archive.extractall(root)
        yield root


def _portable_reference(root, manifest, external, supplied):
    """Resolve exported paths only; never fall back to the original machine."""
    if not isinstance(supplied, str): return None
    candidate = Path(supplied)
    if not candidate.is_absolute():
        relative = candidate
    else:
        mapping = external.get("paths", external.get("mappings", external)) if isinstance(external, dict) else {}
        choices = []
        if manifest.get("source_root"): choices.append((manifest["source_root"], "."))
        choices.extend((value, ".") for value in manifest.get("source_roots", []))
        if isinstance(mapping, dict):
            for original, exported in mapping.items():
                if isinstance(exported, dict): exported = exported.get("bundle_relative_path", exported.get("bundle_path", exported.get("path")))
                if isinstance(original, str) and isinstance(exported, str): choices.append((original, exported))
        matches = []
        for original, exported in choices:
            base = Path(original)
            if base.is_absolute() and (candidate == base or candidate.is_relative_to(base)):
                matches.append((len(base.parts), Path(exported) / candidate.relative_to(base)))
        if not matches: return None
        relative = max(matches, key=lambda item: item[0])[1]
    if relative.is_absolute() or ".." in relative.parts: return None
    path = root / relative
    if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()): return None
    return path


def _exported_hash(path):
    if path.is_file(): return _digest(path.read_bytes())
    if path.is_dir():
        files = {p.relative_to(path).as_posix(): _digest(p.read_bytes()) for p in sorted(path.rglob("*"))
                 if p.is_file() and not any(part in (".git", "__pycache__", ".venv") for part in p.relative_to(path).parts) and p.suffix != ".pyc"}
        return _digest(json.dumps(files, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode())
    return None


def _frozen_links(root, manifest, errors, blockers):
    external = read_json(root / "external_path_map.json", {})
    redactions = read_json(root / "redactions.json", {})
    transformed = {r["path"]: r for r in redactions.get("transformations", [])}
    skipped = set(redactions.get("skipped", []))
    checks = []
    def check(document, pointer, supplied, expected):
        path = _portable_reference(root, manifest, external, supplied)
        result = {"document": document, "pointer": pointer, "original_path": supplied, "expected_sha256": expected,
                  "exported_path": path.relative_to(root).as_posix() if path else None}
        if path is None:
            result["status"] = "unmapped"; blockers.append("unresolved_frozen_input:" + document + ":" + pointer)
        elif not path.exists():
            result["status"] = "missing_exported_input"; blockers.append("missing_frozen_input:" + result["exported_path"])
        else:
            actual = _exported_hash(path); relative = result["exported_path"]
            result["actual_exported_sha256"] = actual
            if actual == expected:
                result["status"] = "verified"
            elif relative in transformed and transformed[relative].get("original_sha256") == expected and transformed[relative].get("exported_sha256") == actual:
                result["status"] = "redacted_original_unavailable"; blockers.append("frozen_input_redacted:" + relative)
            elif path.is_dir() and any(p.startswith(relative.rstrip("/") + "/") for p in skipped):
                result["status"] = "incomplete_exported_tree"; blockers.append("frozen_tree_incomplete_export:" + relative)
            elif path.is_dir() and any(p.startswith(relative.rstrip("/") + "/") for p in transformed):
                result["status"] = "redacted_original_tree_unavailable"; blockers.append("frozen_tree_redacted:" + relative)
            else:
                result["status"] = "mismatch"; errors.append("frozen_input_hash_mismatch:" + document + ":" + pointer)
        checks.append(result)
    def walk(document, value, pointer=""):
        if isinstance(value, dict):
            if isinstance(value.get("path"), str) and isinstance(value.get("sha256"), str): check(document, pointer, value["path"], value["sha256"])
            for prefix in ("selection", "execution_manifest"):
                if isinstance(value.get(prefix + "_path"), str) and isinstance(value.get(prefix + "_sha256"), str): check(document, pointer + "/" + prefix, value[prefix + "_path"], value[prefix + "_sha256"])
            for key, item in value.items(): walk(document, item, pointer + "/" + key)
        elif isinstance(value, list):
            for index, item in enumerate(value): walk(document, item, pointer + "/" + str(index))
    for path in [root / "sealed_evaluation_manifest.json", *sorted(root.glob("evaluation_closure*.json"))]:
        if not path.is_file(): continue
        value = read_json(path, {})
        walk(path.name, value)
        if path.name.startswith("evaluation_closure") and value.get("evaluation_manifest_sha256"):
            check(path.name, "/evaluation_manifest_sha256", "sealed_evaluation_manifest.json", value["evaluation_manifest_sha256"])
    return checks


def _verify(root):
    errors, blockers, warnings = [], [], []
    manifest = read_json(root / "bundle_manifest.json", {})
    if not manifest:
        errors.append("missing_bundle_manifest")
    listed = manifest.get("files", {})
    for relative, expected in listed.items():
        path = root / relative
        if Path(relative).is_absolute() or ".." in Path(relative).parts:
            errors.append("unsafe_manifest_path:" + relative); continue
        if not path.is_file() or path.is_symlink():
            errors.append("missing_artifact:" + relative)
        elif _digest(path.read_bytes()) != expected:
            errors.append("hash_mismatch:" + relative)
    actual = {str(p.relative_to(root)) for p in root.rglob("*") if p.is_file()}
    unlisted = actual - set(listed) - {"bundle_manifest.json", "verification_report.json"}
    errors.extend("unlisted_artifact:" + p for p in sorted(unlisted))
    if not (root / "completeness.json").is_file():
        errors.append("missing_completeness_record")
    completeness = read_json(root / "completeness.json", {})
    blockers.extend(completeness.get("blockers", []))
    for file in REQUIRED:
        if not (root / file).exists():
            errors.append("missing_required_ledger:" + file)
    try:
        data = load_records(root)
    except (ValueError, OSError) as exc:
        errors.append("unreadable_ledger:" + str(exc))
        return _result(errors, blockers, warnings)
    # Duplicate IDs with conflicting contents are corruption; exact mirrored rows
    # in root and per-run ledgers are permitted and deduplicated for reporting.
    identities = {}
    for path in sorted(root.rglob("*.jsonl")):
        if path.name not in LEDGERS or "evaluator_only" in path.parts: continue
        for number, line in enumerate(path.read_text().splitlines(), 1):
            if not line.strip(): continue
            try: row = json.loads(line)
            except ValueError: errors.append(f"invalid_jsonl:{path.relative_to(root)}:{number}"); continue
            if not row.get("id"):
                blockers.append(f"record_missing_stable_id:{path.relative_to(root)}:{number}")
            identity = rid(row)
            if identity in identities and identities[identity] != row:
                errors.append("conflicting_record_id:" + identity)
            identities[identity] = row
            if not row.get("producer"):
                blockers.append("record_missing_producer:" + identity)
            if not _timestamp(row.get("timestamp", row.get("frozen_at", row.get("evaluated_at")))):
                blockers.append("record_missing_timestamp:" + identity)
    run_manifest = data["manifest"]
    planned = run_manifest.get("planned_runs", [])
    planned = [r if isinstance(r, dict) else {"run_id": r} for r in planned]
    pids = [r.get("run_id") for r in planned]
    if len(pids) != len(set(pids)) or None in pids: errors.append("invalid_planned_run_ids")
    runs = {r.get("run_id", rid(r)): r for r in data["runs"]}
    attempted = run_manifest.get("attempted_runs", list(runs))
    aids = [r.get("run_id") if isinstance(r, dict) else r for r in attempted]
    if len(aids) != len(set(aids)): errors.append("duplicate_attempted_run")
    for run in aids:
        if run not in pids: errors.append("unplanned_attempt:" + str(run))
        if run not in runs: errors.append("attempt_missing_run_log:" + str(run))
    for run in runs:
        planned_row = next((r for r in planned if r.get("run_id") == run), {})
        for field in ("issue_id", "condition", "repetition", "candidate_order"):
            if field in planned_row and planned_row[field] != runs[run].get(field): errors.append("planned_actual_mismatch:" + run + ":" + field)
        if run not in aids: errors.append("run_missing_attempt_accounting:" + run)
    for run in set(pids) - set(aids): blockers.append("planned_run_not_attempted:" + run)
    for name in ("raw_runs.jsonl", "reviews.jsonl", "usage.jsonl", "selections.jsonl", "contrasts.jsonl", "plans.jsonl", "versions.jsonl", "test_versions.jsonl", "suite_changes.jsonl", "citation_resolutions.jsonl", "model_calls.jsonl"):
        for row in data[name]:
            if row.get("run_id") not in aids: errors.append("record_unaccounted_run:" + rid(row))
            run = runs.get(row.get("run_id"), {})
            for field in ("issue_id", "condition", "repetition"):
                if run and row.get(field) != run.get(field): errors.append("record_run_metadata_mismatch:" + rid(row) + ":" + field)
    protocol = data["protocol"]
    protocol_time = _timestamp(run_manifest.get("protocol_frozen_at", protocol.get("frozen_at")))
    if not protocol_time: blockers.append("missing_protocol_freeze")
    by_selection = {s.get("run_id"): s for s in data["selections.jsonl"]}
    if len(by_selection) != len(data["selections.jsonl"]): errors.append("multiple_selections_for_run")
    shared_orders = {}
    for run in runs.values():
        pair = (run.get("issue_id"), run.get("repetition"))
        order = (run.get("candidate_order"), run.get("order_seed"))
        if pair in shared_orders and shared_orders[pair] != order: errors.append("unmatched_candidate_order_or_seed:" + str(pair))
        shared_orders[pair] = order
    for run_id, run in runs.items():
        reviews = [r for r in data["reviews.jsonl"] if r.get("run_id") == run_id]
        executions = [r for r in data["raw_runs.jsonl"] if r.get("run_id") == run_id]
        usage = [r for r in data["usage.jsonl"] if r.get("run_id") == run_id]
        tests = run.get("final_tests", [])
        versions = [t for t in data["versions.jsonl"] if t.get("run_id") == run_id]
        all_tests = {t.get("test_version_id", t.get("version_id")): t for t in versions + tests}
        for review in reviews:
            test = all_tests.get(review.get("test_version_id"))
            if not test: errors.append("review_missing_test_version:" + rid(review))
            elif review.get("test_sha256") != test.get("test_sha256", test.get("source_sha256")):
                errors.append("review_test_hash_mismatch:" + rid(review))
        contrasts = {r.get("contrast_id") for r in data["contrasts.jsonl"] if r.get("run_id") == run_id}
        plans = [r for r in data["plans.jsonl"] if r.get("run_id") == run_id]
        plan_ids = {r.get("plan_id") for r in plans}
        for plan in plans:
            if plan.get("contrast_id") not in contrasts: errors.append("plan_missing_contrast:" + rid(plan))
        for test in all_tests.values():
            if test.get("parent_version_id") and test["parent_version_id"] not in all_tests: errors.append("test_missing_parent_version:" + rid(test))
            if run.get("condition") == "P" and test.get("plan_id") and test["plan_id"] not in plan_ids: errors.append("test_missing_plan:" + rid(test))
            if run.get("condition") == "P" and test.get("contrast_id") and test["contrast_id"] not in contrasts: errors.append("test_missing_contrast:" + rid(test))
        for execution in executions:
            if execution.get("candidate_id") not in ["original", *run.get("candidate_order", [])]: errors.append("unexpected_execution_code_version:" + rid(execution))
            version = execution.get("test_version_id")
            test = all_tests.get(version)
            if not test: errors.append("execution_missing_test_version:" + rid(execution)); continue
            sha = test.get("test_sha256", test.get("source_sha256"))
            if execution.get("test_sha256") != sha: errors.append("execution_test_hash_mismatch:" + rid(execution))
            matching = [r for r in reviews if r.get("test_version_id") == version and r.get("test_sha256") == sha and r.get("verdict", r.get("status")) in ("admit", "admitted")]
            if execution.get("candidate_id") != "original":
                if not matching: errors.append("candidate_execution_without_matching_review:" + rid(execution))
                elif not any(_timestamp(r.get("frozen_at")) and _timestamp(execution.get("started_at")) and _timestamp(r["frozen_at"]) <= _timestamp(execution["started_at"]) for r in matching):
                    errors.append("candidate_execution_before_review_freeze:" + rid(execution))
            if execution.get("status") == "fail" and (execution.get("valid") is not True or execution.get("reach_verified") is not True or execution.get("observation_verified") is not True or execution.get("supported_expectation") is not True or execution.get("kind") in ("harness_error", "environment_error", "unclassified_timeout", "import_error")):
                errors.append("unknown_as_fail:" + rid(execution))
            start = _timestamp(execution.get("started_at"))
            if protocol_time and start and start < protocol_time: errors.append("execution_before_protocol_freeze:" + rid(execution))
            if run.get("condition") == "B1" and execution.get("candidate_id") != "original":
                frozen = _timestamp(run.get("final_suite_frozen_at"))
                if not frozen or not start or start < frozen: errors.append("B1_candidate_execution_before_suite_freeze:" + rid(execution))
            for kind in ("stdout", "stderr"):
                if kind not in execution and not execution.get(kind + "_path"):
                    errors.append("missing_execution_log:" + rid(execution) + ":" + kind)
                path = execution.get(kind + "_path")
                if path and not Path(path).is_absolute() and not (root / run.get("_path", "") / path).is_file(): errors.append("missing_execution_log:" + str(path))
            for field in ("started_at", "ended_at", "exit_status", "timeout", "stage", "repeat"):
                if field not in execution: blockers.append("execution_missing_" + field + ":" + rid(execution))
        for test in all_tests.values():
            source = test.get("source", test.get("test_code"))
            sha = test.get("test_sha256", test.get("source_sha256"))
            if source is not None and _digest(source.encode()) != sha: errors.append("test_source_hash_mismatch:" + rid(test))
            path = test.get("source_path")
            if path and not Path(path).is_absolute() and ((not (root / run.get("_path", "") / path).is_file()) or _digest((root / run.get("_path", "") / path).read_bytes()) != sha): errors.append("test_source_path_mismatch:" + rid(test))
            if source is None and not path: blockers.append("missing_test_source:" + rid(test))
        caps = run.get("budget_caps", run.get("budgets", protocol.get("budgets", protocol.get("budget", {}))))
        last_usage = sorted(usage, key=lambda r: (r.get("timestamp", ""), rid(r)))[-1] if usage else {}
        counters = last_usage.get("cumulative", last_usage)
        model_calls = [r for r in data["model_calls.jsonl"] if r.get("run_id") == run_id]
        process_counts = [execution.get("process_count", 1) for execution in executions]
        if any(type(count) is not int or count < 1 for count in process_counts):
            errors.append("invalid_controlled_process_count:" + run_id)
            charged_processes = None
        else:
            charged_processes = sum(process_counts)
        totals = {"model_requests": len(model_calls)}
        if charged_processes is not None:
            totals["subprocess_executions"] = charged_processes
        for execution in executions:
            support = execution.get("execution_support")
            if support is not None and (not isinstance(support, dict)
                    or type(support.get("process_count")) is not int
                    or support["process_count"] != len(support.get("processes", []))
                    or execution.get("process_count") != 1 + support["process_count"]):
                errors.append("helper_process_receipt_mismatch:" + rid(execution))
        if counters.get("calls", 0) != len(model_calls): errors.append("model_call_accounting_mismatch:" + run_id)
        if run.get("calls", len(model_calls)) != len(model_calls): errors.append("missing_model_call_logs:" + run_id)
        if charged_processes is not None and run.get("processes", charged_processes) != charged_processes:
            errors.append("missing_execution_records:" + run_id)
        cap_aliases = {"model_requests": ("max_model_requests", "model_requests", "max_requests", "max_calls"), "subprocess_executions": ("max_subprocess_executions", "subprocess_executions", "max_test_processes", "max_processes"), "input_tokens": ("max_input_tokens", "input_tokens"), "output_tokens": ("max_output_tokens", "output_tokens"), "reasoning_tokens": ("max_reasoning_tokens", "reasoning_tokens"), "cost_usd": ("max_cost_usd", "cost_usd"), "reported_tokens": ("max_total_tokens",)}
        for field in ("input_tokens", "output_tokens", "reasoning_tokens", "cost_usd", "reported_tokens"):
            value = counters.get(field, counters.get("reported_cost_usd") if field == "cost_usd" else None)
            if isinstance(value, (int, float)) and not isinstance(value, bool): totals[field] = value
            elif usage: blockers.append("unknown_actual_usage:" + run_id + ":" + field)
        for metric, aliases in cap_aliases.items():
            cap = next((caps[x] for x in aliases if x in caps), None)
            if cap is not None and metric in totals and totals[metric] > cap: errors.append("budget_exceeded:" + run_id + ":" + metric)
        if run.get("condition") != "B0":
            for entry in model_calls:
                for kind in ("request", "response"):
                    rel = entry.get(kind + "_path")
                    if not rel:
                        if kind == "response" and entry.get("status") == "error": blockers.append("provider_response_unavailable:" + rid(entry))
                        else: errors.append("missing_model_log_pointer:" + rid(entry) + ":" + kind)
                    elif Path(rel).is_absolute(): blockers.append("nonportable_model_log_pointer:" + rid(entry) + ":" + kind)
                    else:
                        path = root / run.get("_path", "") / rel
                        if not path.is_file(): errors.append("missing_model_log:" + rel)
                        elif entry.get(kind + "_sha256"):
                            obj = read_json(path)
                            # Engine hashes compact sorted canonical JSON; exported
                            # hashes independently cover sanitized artifact bytes.
                            raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
                            if _digest(raw.encode()) != entry[kind + "_sha256"] and _digest(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()) != entry[kind + "_sha256"]:
                                errors.append("model_log_hash_mismatch:" + rid(entry) + ":" + kind)
                if entry.get("usage_id") not in {rid(u) for u in usage}: errors.append("model_call_missing_usage:" + rid(entry))
            if usage and not counters.get("model_id", counters.get("model")) and counters.get("accounting_kind") != "synthetic": blockers.append("missing_actual_model_identity:" + run_id)
        selection = by_selection.get(run_id)
        if not selection:
            blockers.append("missing_selection:" + run_id)
        else:
            try:
                expected = derive_selection(run.get("candidate_order", selection.get("candidate_order")), tests, reviews, executions, run_id=run_id, condition=run.get("condition"), required_repeats=selection.get("required_repeats", 2), run_status=run.get("status", "incomplete"))
                if decision_digest(expected) != decision_digest(selection): errors.append("incorrect_selection:" + run_id)
            except (ValueError, TypeError) as exc: errors.append("selection_recompute_error:" + run_id + ":" + str(exc))
            frozen = _timestamp(selection.get("frozen_at", run.get("selection_frozen_at")))
            latest = max((_timestamp(e.get("ended_at")) for e in executions if _timestamp(e.get("ended_at"))), default=None)
            if not frozen: blockers.append("missing_selection_freeze:" + run_id)
            elif latest and frozen < latest: errors.append("selection_frozen_before_execution_end:" + run_id)
        if run.get("status") not in ("complete", "completed"): blockers.append("incomplete_run:" + run_id)
        if run.get("condition") != "B0" and not model_calls: blockers.append("no_recorded_generation_calls:" + run_id)
        if counters.get("accounting_kind") == "synthetic" or run.get("usage", {}).get("accounting_kind") == "synthetic": blockers.append("synthetic_engineering_run_not_scientific_evidence:" + run_id)
    evaluation_labels = {}
    for evaluation in data["independent_evaluation.jsonl"]:
        identity = (evaluation.get("issue_id"), evaluation.get("candidate_id"))
        label = {k: evaluation.get(k) for k in ("status", "complete", "components", "evaluation_suite_frozen_at")}
        if identity in evaluation_labels and evaluation_labels[identity] != label: errors.append("conflicting_independent_evaluations:" + str(identity))
        evaluation_labels[identity] = label
        frozen = _timestamp(evaluation.get("evaluation_suite_frozen_at"))
        evaluated = _timestamp(evaluation.get("evaluated_at", evaluation.get("timestamp")))
        relevant = [r for r in runs.values() if r.get("issue_id") == evaluation.get("issue_id")]
        for run in relevant:
            generated = _timestamp(run.get("started_at", run.get("generated_at", run.get("timestamp"))))
            if not frozen or not generated or frozen > generated: errors.append("evaluation_not_frozen_before_generation:" + rid(evaluation))
            selection = by_selection.get(run.get("run_id"), {})
            sf = _timestamp(selection.get("frozen_at", run.get("selection_frozen_at")))
            if not sf or not evaluated or sf > evaluated: errors.append("evaluation_before_selection_freeze:" + rid(evaluation))
        components = evaluation.get("components", {})
        if evaluation.get("status") == "success" and (evaluation.get("complete") is not True or set(components) != {"E1", "E2", "E3"} or any(c.get("status") != "success" or c.get("complete") is not True for c in components.values())):
            errors.append("invalid_full_evaluation_success:" + rid(evaluation))
    for artifact in ("candidate_manifest.json", "visible_test_manifest.json", "sealed_evaluation_manifest.json"):
        if not read_json(root / artifact, {}): blockers.append("empty_required_manifest:" + artifact)
    for run_id, run in runs.items():
        issue = run.get("issue_id")
        for candidate in run.get("candidate_order", []):
            candidate_evaluations = [r for r in data["independent_evaluation.jsonl"] if r.get("issue_id") == issue and r.get("candidate_id") == candidate]
            if not candidate_evaluations or not all(r.get("complete") is True for r in candidate_evaluations):
                blockers.append("candidate_evaluation_incomplete:" + str(issue) + ":" + str(candidate))
    if any(case.get("cohort") == "synthetic" for case in data["cases.jsonl"]): blockers.append("synthetic_cohort_not_scientific_effectiveness_evidence")
    if not data["independent_evaluation.jsonl"]: blockers.append("independent_evaluation_unavailable")
    if not data["audit_labels.jsonl"]: blockers.append("independent_human_audit_unavailable")
    for selection in data["selections.jsonl"]:
        choice = selection.get("recommendation") or selection.get("administrative_fallback") or selection.get("fallback_recommendation")
        first = (selection.get("candidate_order") or [None])[0]
        if choice == first: continue
        for version in {v for values in selection.get("rejected", selection.get("eliminated", {})).values() for v in values}:
            labels = [r for r in data["audit_labels.jsonl"] if r.get("test_version_id") == version and r.get("producer") == "human" and r.get("independent") is True]
            if len({r.get("reviewer_id") for r in labels if r.get("reviewer_id")}) < 2:
                blockers.append("outcome_changing_test_missing_two_human_reviews:" + version)
            if len({r.get("verdict") for r in labels}) > 1 or any(r.get("disagreement_resolved") is False for r in labels):
                blockers.append("unresolved_human_audit_disagreement:" + version)
    if not run_manifest.get("generation_access_ended"):
        blockers.append("generation_access_not_recorded_closed")
    stored = read_json(root / "report_metrics.json")
    # Immutable older bundles retain their original metric semantics and tables.
    # New exports always use v2: invalid administrative fallbacks receive no
    # method-selection credit. Verification of v1 is compatibility, not approval.
    metric_schema = stored.get("schema_version", 1) if stored else 2
    computed = compute_metrics(data, schema_version=metric_schema)
    if stored is None: errors.append("missing_report_metrics")
    elif stored != computed: errors.append("incorrect_aggregate_or_denominator")
    # Compare all generated tables with freshly generated tables in an isolated
    # copy; report generation never mutates archived input or starts experiments.
    if stored is not None:
        with tempfile.TemporaryDirectory(prefix="recompute-report-") as tmp:
            shadow = Path(tmp) / "bundle"
            shutil.copytree(root, shadow)
            generate_report(shadow, schema_version=metric_schema)
            for name in ("summary.csv", "results.tex", "issue_level_results.json"):
                if not (root / name).is_file() or (root / name).read_bytes() != (shadow / name).read_bytes(): errors.append("incorrect_aggregate_table:" + name)
    link_checks = _frozen_links(root, manifest, errors, blockers)
    warnings.extend(["File consistency cannot establish semantic oracle validity, effective access isolation, or general software correctness.", "An integrity pass on an incomplete bundle does not establish scientific completion."])
    if metric_schema == 1:
        warnings.append("Legacy metric schema v1 includes administrative fallback outcomes in selection rates; do not interpret those rates as completed or test-supported method selection.")
    result = _result(errors, blockers, warnings)
    result["frozen_input_link_checks"] = link_checks
    return result


def _result(errors, blockers, warnings):
    errors = sorted(set(errors)); blockers = sorted(set(blockers))
    return {"schema_version": 1, "integrity_passed": not errors, "scientifically_complete": not errors and not blockers,
            "exit_status": 0 if not errors else 1, "errors": errors, "blockers": blockers, "warnings": sorted(set(warnings)),
            "mode": "offline_no_models_no_experiments"}


def verify_bundle(path, report_path=None):
    """Verify ZIP/directory. Return machine-readable errors and completeness."""
    try:
        with _bundle_root(path) as root: result = _verify(root)
    except (OSError, ValueError, zipfile.BadZipFile, KeyError, TypeError) as exc:
        result = _result(["unreadable_bundle:" + str(exc)], [], [])
    if report_path is not None:
        Path(report_path).write_text(_canonical(result))
    return result


def export_bundle(source_dir, output_zip=None):
    """Export all attempt evidence, sanitized before hashes, without hidden reads.

    Missing artifacts become explicit blocker entries and empty required ledgers;
    their absence is never presented as a successful or reconstructed run.
    """
    source = Path(source_dir).resolve()
    output = Path(output_zip).resolve() if output_zip else source / "review_bundle.zip"
    if output.exists(): raise FileExistsError("Refusing to overwrite an existing review bundle: " + str(output))
    output.parent.mkdir(parents=True, exist_ok=True)
    redactions, skipped, transformations = [], [], []
    policy = _export_policy(source)
    with tempfile.TemporaryDirectory(prefix="comparison-bundle-") as tmp:
        root = Path(tmp)
        for current, dirs, files in os.walk(source, followlinks=False):
            directory = Path(current)
            dirs[:] = sorted(d for d in dirs if d not in EXCLUDED_PARTS and not (directory / d).is_symlink())
            # Preserve the existence of intentionally empty source directories;
            # they are different from missing artifact directories.
            (root / directory.relative_to(source)).mkdir(parents=True, exist_ok=True)
            for filename in sorted(files):
                path = directory / filename
                relative = path.relative_to(source)
                if path == output or filename in ("review_bundle.zip", "bundle_manifest.json", "verification_report.json") or filename.endswith(".pyc"): continue
                if path.is_symlink(): skipped.append(str(relative)); continue
                target = root / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                original_payload = payload = path.read_bytes()
                synthetic_values = _synthetic_values(policy, relative.as_posix())
                prior_redactions = len(redactions)
                try:
                    text = payload.decode("utf-8")
                    if filename.endswith(".json"):
                        original_object = json.loads(text)
                        sanitized = _sanitize(original_object, redactions, str(relative), synthetic_values)
                        # Frozen byte hashes remain valid when no redaction occurs.
                        if sanitized != original_object: payload = _canonical(sanitized).encode()
                    elif filename.endswith(".jsonl"):
                        converted = []
                        for i, line in enumerate(text.splitlines(keepends=True), 1):
                            if not line.strip(): converted.append(line); continue
                            original_object = json.loads(line)
                            sanitized = _sanitize(original_object, redactions, str(relative) + ":" + str(i), synthetic_values)
                            converted.append(line if sanitized == original_object else json.dumps(sanitized, sort_keys=True) + ("\n" if line.endswith("\n") else ""))
                        payload = "".join(converted).encode()
                    else:
                        payload = _sanitize(text, redactions, str(relative), synthetic_values).encode()
                except UnicodeDecodeError:
                    skipped.append(str(relative)); continue
                except ValueError:
                    payload = _sanitize(text, redactions, str(relative), synthetic_values).encode()
                if payload != original_payload:
                    transformations.append({"path": relative.as_posix(), "original_sha256": _digest(original_payload), "exported_sha256": _digest(payload),
                        "reason": "sanitization", "redaction_count": len(redactions) - prior_redactions,
                        "interpretability": "Original frozen hashes are retained; sanitized bytes cannot substitute for original semantic evidence."})
                target.write_bytes(payload)
        blockers = list(read_json(root / "execution_manifest.json", {}).get("blockers", []))
        for name in REQUIRED:
            if not (root / name).exists():
                blockers.append("missing_artifact:" + name)
                (root / name).write_text("" if name.endswith(".jsonl") else "{}\n")
        for name in REQUIRED_DIRS:
            if not (root / name).exists(): blockers.append("missing_directory:" + name)
            (root / name).mkdir(exist_ok=True)
        if skipped: blockers.extend("not_exported:" + p for p in skipped)
        if redactions: blockers.append("redactions_require_interpretability_review")
        (root / "redactions.json").write_text(_canonical({"redactions": redactions, "transformations": transformations, "skipped": skipped, "environment_allowlist": sorted(ENV_ALLOWLIST), "synthetic_fixture_policy": policy}))
        (root / "completeness.json").write_text(_canonical({"scientific_status": "incomplete" if blockers else "pending_verification", "blockers": sorted(set(blockers)), "no_missing_evidence_reconstructed": True}))
        generate_report(root)
        for name in REQUIRED_DIRS:
            index_path = root / name / "ARTIFACT_INDEX.txt"
            indexed = sorted(str(path.relative_to(root)) for path in root.rglob("*")
                             if path.is_file() and path != index_path and name in path.relative_to(root).parts[:-1])
            index_path.write_text("Exported artifact locations (index only, not additional evidence).\n"
                                  + ("\n".join(indexed) if indexed else "No files of this artifact type were recorded.") + "\n")
        # Include exact implementation used to derive reports/decisions, separately
        # from the supplied code snapshot manifest.
        code = root / "report_code"; code.mkdir(exist_ok=True)
        (code / "__init__.py").write_text("\"\"\"Offline exported consistency verifier.\"\"\"\n")
        (root / "verify_export.py").write_text("import json, sys\nsys.dont_write_bytecode = True\nfrom pathlib import Path\nfrom report_code.bundle import verify_bundle\nresult = verify_bundle(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).parent)\nprint(json.dumps(result, indent=2))\nraise SystemExit(result['exit_status'])\n")
        for name in ("bundle.py", "reporting.py", "selection.py"):
            shutil.copyfile(Path(__file__).with_name(name), code / name)
        index = ["STRUCTURED PATCH COMPARISON REVIEW BUNDLE", "", "Scope and attempted/planned runs: execution_manifest.json", "Status: completeness.json and verification_report.json (integrity and scientific completion are separate)", "Protocol: protocol.json; exact implementation: report_code/", "Tables: summary.csv, results.tex, report_metrics.json (raw numerator/denominator IDs and locations)", "Cases: per_case_reports/; raw ledgers: *.jsonl and nested run directories", "Audit packets: audit_packets/ (PRIVATE_LINKS.json is not given to blinded reviewers)", "Anomalies/redactions: completeness.json, redactions.json, verification_report.json", "Standalone verification after extraction: python3 verify_export.py .", "Repository verification: python3 -m repair_comparison verify-bundle --bundle review_bundle.zip", "Replay instructions and availability: README.txt", "", "Integrity cannot establish oracle correctness, absence of leakage, or general software correctness."]
        (root / "REVIEW_INDEX.txt").write_text("\n".join(index) + "\n")
        if not (root / "README.txt").exists():
            (root / "README.txt").write_text("This bundle preserves an incomplete or completed batch as recorded. Inspect verification_report.json. No new model calls or experiments are performed by verification. Pinned-environment replay requires the separately documented source archives and dependencies; unavailable inputs remain blockers.\n")
        files = {str(p.relative_to(root)): _digest(p.read_bytes()) for p in sorted(root.rglob("*")) if p.is_file() and p.name not in ("bundle_manifest.json", "verification_report.json")}
        (root / "bundle_manifest.json").write_text(_canonical({"schema_version": 1, "created_at": _now(), "hash_scope": "sanitized_exported_bytes", "source_root": str(source), "source_roots": sorted({str(source), str(Path(source_dir).absolute())}), "files": files}))
        report = _verify(root)
        (root / "verification_report.json").write_text(_canonical(report))
        with zipfile.ZipFile(output, "x", compression=zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(root.rglob("*")):
                if path.is_file(): archive.write(path, str(path.relative_to(root)))
    # Check the actual ZIP, not merely the staging directory.
    verified = verify_bundle(output)
    return {"path": str(output), "sha256": _digest(output.read_bytes()), **verified}
