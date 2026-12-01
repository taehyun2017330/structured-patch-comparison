"""Deterministic selection from reviewed, version-bound fresh-process evidence.

This module has no model or evaluator access. Unknowns never eliminate a repair.
"""
from __future__ import annotations

import hashlib
from datetime import datetime
import json

RULE = "reviewed-stable-v1:first-survivor-on-tie;first-frozen-on-empty;administrative-only-on-inconclusive"


def _time(value):
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.timestamp() if parsed.tzinfo else None
    except (ValueError, TypeError, AttributeError):
        return None


def _version(row):
    return row.get("test_version_id", row.get("version_id", row.get("test_id")))


def _hash(row):
    return row.get("test_sha256", row.get("source_sha256"))


def _identity(row):
    return row.get("id", row.get("execution_id", row.get("review_id", _version(row))))


def _review_for(test, reviews):
    relevant = [r for r in reviews if _version(r) == _version(test) and _hash(r) == _hash(test)]
    return sorted(relevant, key=lambda r: (_time(r.get("frozen_at")) or float("-inf"), str(_identity(r))))[-1] if relevant else None


def _evidence(test, candidate, reviews, executions, required_repeats):
    review = _review_for(test, reviews)
    if not review or review.get("verdict", review.get("status")) not in ("admit", "admitted"):
        return {"status": "unknown", "execution_ids": [], "reason": "no_matching_admitted_review"}
    rows = [r for r in executions if _version(r) == _version(test)
            and r.get("candidate_id", r.get("code_version")) == candidate
            and r.get("stage", "final") == "final"]
    ids = [_identity(r) for r in rows]
    failures = []
    for row in rows:
        if not _hash(test) or _hash(row) != _hash(test):
            failures.append("test_hash_mismatch")
        if _time(review.get("frozen_at")) is None or _time(row.get("started_at")) is None or _time(review["frozen_at"]) > _time(row["started_at"]):
            failures.append("review_not_frozen_before_execution")
        if not all(row.get(key) is True for key in ("valid", "reach_verified", "observation_verified")):
            failures.append("required_execution_validation_missing")
        if row.get("status") not in ("pass", "fail"):
            failures.append("unknown_execution")
        if row.get("status") == "fail" and row.get("supported_expectation") is not True:
            failures.append("unsupported_failure")
    repeats = [r.get("repeat") for r in rows]
    if len(rows) < required_repeats or len(set(repeats)) != len(rows) or None in repeats:
        failures.append("missing_or_duplicate_fresh_repetitions")
    process_ids = [r.get("process_id") for r in rows if r.get("process_id") is not None]
    if process_ids and len(set(process_ids)) != len(process_ids): failures.append("process_reused_between_repetitions")
    statuses = {r.get("status") for r in rows}
    if len(statuses) != 1:
        failures.append("unstable_or_missing_outcome")
    return {"status": "unknown" if failures else next(iter(statuses)),
            "execution_ids": ids, "review_id": _identity(review),
            "reason": ";".join(sorted(set(failures))) if failures else "stable_reviewed_evidence"}


def derive_selection(candidate_order, tests, reviews, executions, *, run_id=None,
                     condition=None, required_repeats=2, run_status="complete"):
    """Derive selection; any unresolved admitted final evidence is inconclusive.

    `tests` contains final test versions only. Rejected/abandoned versions remain
    in the ledger but cannot eliminate candidates. A fallback is always recorded
    separately and is not an evidence-supported choice.
    """
    if not candidate_order or len(candidate_order) != len(set(candidate_order)) or any(not isinstance(x, str) or not x for x in candidate_order):
        raise ValueError("candidate_order must contain distinct nonempty candidate IDs")
    if not isinstance(required_repeats, int) or required_repeats < 2:
        raise ValueError("required_repeats must be at least two")
    if len({_version(t) for t in tests}) != len(tests) or any(not _version(t) for t in tests):
        raise ValueError("final test versions must have unique IDs")
    if run_id:
        for collection in (tests, reviews, executions):
            if any(r.get("run_id", run_id) != run_id for r in collection):
                raise ValueError("cross-run evidence is forbidden")
    matrix = []
    rejected = {cid: [] for cid in candidate_order}
    unresolved = {cid: [] for cid in candidate_order}
    ignored = []
    original_unknown = []
    for test in tests:
        review = _review_for(test, reviews)
        if review and review.get("verdict", review.get("status")) in ("reject", "rejected", "unresolved", "abstain"):
            ignored.append({"test_version_id": _version(test), "review_id": _identity(review), "reason": review.get("verdict", review.get("status"))})
            continue
        evidence = {cid: _evidence(test, cid, reviews, executions, required_repeats) for cid in candidate_order}
        original = _evidence(test, "original", reviews, executions, required_repeats) if test.get("require_original", True) else None
        if original and original["status"] == "unknown":
            original_unknown.append(_version(test))
        matrix.append({"test_version_id": _version(test), "test_sha256": _hash(test),
                       "outcomes": {cid: e["status"] for cid, e in evidence.items()},
                       "evidence": evidence, "original": original})
        for cid, item in evidence.items():
            if item["status"] == "fail":
                rejected[cid].append(_version(test))
            elif item["status"] == "unknown":
                unresolved[cid].append(_version(test))
    survivors = [cid for cid in candidate_order if not rejected[cid]]
    if condition == "B0":
        if tests or executions or reviews:
            raise ValueError("B0 cannot contain generation evidence")
        status = "existing_tests_only"
    elif not matrix:
        status = "no_valid_tests"
    elif original_unknown or any(unresolved.values()):
        status = "inconclusive"
    elif not survivors:
        status = "no_survivors"
    elif len(survivors) == 1:
        status = "unique_survivor"
    else:
        status = "tie"
    if run_status not in ("complete", "completed"):
        status = "inconclusive"
    selected = survivors[0] if status == "unique_survivor" else None
    fallback = survivors[0] if status == "tie" else candidate_order[0]
    result = {"schema_version": 1, "rule": RULE, "run_id": run_id, "condition": condition, "run_status": run_status,
              "candidate_order": list(candidate_order), "status": status, "state": status,
              "selected_candidate": selected, "selected": selected, "survivors": survivors,
              "rejected": {c: v for c, v in rejected.items() if v},
              "eliminated": {c: v for c, v in rejected.items() if v},
              "unresolved": {c: v for c, v in unresolved.items() if v},
              "original_unresolved": original_unknown, "ignored_tests": ignored,
              "matrix": matrix, "fallback_recommendation": fallback,
              "recommendation": None if status == "inconclusive" else selected or fallback,
              "administrative_fallback": fallback if status == "inconclusive" else None,
              "used_fallback": status != "unique_survivor" and status != "inconclusive",
              "inconclusive": status == "inconclusive", "required_repeats": required_repeats}
    return result


def decision_digest(selection):
    """Hash only reproducible decision fields, excluding record timestamps."""
    fields = ("candidate_order", "status", "selected_candidate", "survivors", "rejected", "unresolved",
              "original_unresolved", "matrix", "fallback_recommendation", "recommendation", "administrative_fallback", "used_fallback", "rule")
    payload = {k: selection.get(k) for k in fields}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
