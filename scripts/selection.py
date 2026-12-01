"""Shared, outcome-independent test admission and deterministic patch selection."""

from collections.abc import Mapping, Sequence
from copy import deepcopy


class IncompleteSelectionError(RuntimeError):
    """An admitted test has infrastructure errors; ``audit`` preserves its inputs."""

    def __init__(self, audit):
        self.audit = audit
        super().__init__("Infrastructure errors prevent a complete patch selection")


def _sequence(value, name):
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise ValueError(f"{name} must be an ordered sequence")
    return list(value)


def _identifier(value, name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a nonempty string")
    return value


def select_candidate(candidate_order, generated_tests=()):
    """Select from an already eligible, frozen candidate order.

    Each test is {test_id, validity: {status, reason,
    independent_of_outcomes: True}, outcomes: {candidate_id: status}}.
    Validity status is valid/invalid/abstain; outcome status is pass/fail/error.
    Callers must establish validity without candidate or gold outcomes and
    classify genuine candidate exceptions as fail upstream. Only valid tests
    require outcomes for every candidate; excluded tests may be unexecuted.

    Choose the first candidate passing every admitted test. With no admitted
    tests or no survivor, fall back to the first candidate and flag the reason.
    Invalid inputs raise ValueError; admitted infrastructure errors raise
    IncompleteSelectionError. Results and incomplete audits preserve detached
    raw test records, admission decisions, and their supplied reasons.
    """
    order = _sequence(candidate_order, "candidate_order")
    if not order:
        raise ValueError("candidate_order must not be empty")
    for candidate in order:
        _identifier(candidate, "candidate ID")
    if len(set(order)) != len(order):
        raise ValueError("candidate_order contains duplicate IDs")

    tests = deepcopy(_sequence(generated_tests, "generated_tests"))
    candidate_ids = set(order)
    seen_tests = set()
    admitted = []
    excluded = []
    infrastructure_errors = []
    for test in tests:
        if not isinstance(test, Mapping):
            raise ValueError("Each generated test must be a mapping")
        test_id = _identifier(test.get("test_id"), "test_id")
        if test_id in seen_tests:
            raise ValueError(f"Duplicate test_id: {test_id}")
        seen_tests.add(test_id)
        validity = test.get("validity")
        if not isinstance(validity, Mapping):
            raise ValueError(f"{test_id}: validity must be a mapping")
        status = validity.get("status")
        if status not in ("valid", "invalid", "abstain"):
            raise ValueError(f"{test_id}: ambiguous validity status")
        reason = _identifier(validity.get("reason"), "validity reason")
        if validity.get("independent_of_outcomes") is not True:
            raise ValueError(f"{test_id}: validity must be independent of outcomes")
        outcomes = test.get("outcomes")
        if not isinstance(outcomes, Mapping):
            raise ValueError(f"{test_id}: outcomes must be a mapping")
        if set(outcomes) - candidate_ids:
            raise ValueError(f"{test_id}: unknown candidate IDs in outcomes")
        for outcome in outcomes.values():
            if outcome not in ("pass", "fail", "error"):
                raise ValueError(f"{test_id}: ambiguous outcome status")
        if status != "valid":
            excluded.append({"test_id": test_id, "status": status, "reason": reason})
            continue
        if set(outcomes) != candidate_ids:
            raise ValueError(f"{test_id}: missing candidate outcomes")
        admitted.append({"test_id": test_id, "reason": reason})
        infrastructure_errors.extend(
            {"test_id": test_id, "candidate_id": candidate}
            for candidate in order if outcomes[candidate] == "error"
        )

    audit = {
        "candidate_order": order,
        "raw_tests": tests,
        "admitted_tests": admitted,
        "excluded_tests": excluded,
    }
    if infrastructure_errors:
        audit["infrastructure_errors"] = infrastructure_errors
        raise IncompleteSelectionError(audit)

    admitted_ids = {test["test_id"] for test in admitted}
    valid_tests = [test for test in tests if test["test_id"] in admitted_ids]
    survivors = [
        candidate for candidate in order
        if all(test["outcomes"][candidate] == "pass" for test in valid_tests)
    ]
    fallback_reason = (
        "no_valid_tests" if not admitted else "all_candidates_fail" if not survivors else None
    )
    return {
        **audit,
        "selected_candidate": survivors[0] if survivors else order[0],
        "survivors": survivors,
        "tie": len(survivors) > 1,
        "fallback": fallback_reason is not None,
        "fallback_reason": fallback_reason,
    }
