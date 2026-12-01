"""Pure paired aggregation; missing, invalid and unknown outcomes stay visible."""

from __future__ import annotations

from collections import Counter, defaultdict
from itertools import combinations
import re
from typing import Iterable


ARMS = ("existing_tests_only", "issue_only", "patch_aware", "structured")
COMPARABILITY_FIELDS = ("candidate_pool_sha256", "generation_budget_sha256",
                        "selection_policy_sha256", "protocol_sha256")


def _rate(numerator: int, denominator: int) -> dict:
    return {"numerator": numerator, "denominator": denominator,
            "rate": numerator / denominator if denominator else None}


def _metric(reports: list[dict], field: str) -> dict:
    known = [record[field] for record in reports if type(record.get(field)) is bool]
    return dict(_rate(sum(value is True for value in known), len(known)),
                unknown=len(reports) - len(known))


def _sha(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _case_issues(arms: dict[str, list[dict]], required_arms: tuple[str, ...]) -> list[str]:
    issues = []
    for arm in required_arms:
        rows = arms.get(arm, [])
        if not rows:
            issues.append("missing_arm:" + arm)
        elif len(rows) != 1:
            issues.append("duplicate_arm:" + arm)
    if issues:
        return issues
    reports = [arms[arm][0] for arm in required_arms]
    for arm, report in zip(required_arms, reports):
        if report.get("controls_valid") is not True:
            issues.append("invalid_or_missing_controls:" + arm)
        controls = report.get("controls")
        protocol = report.get("evaluation_protocol")
        if not isinstance(controls, dict):
            controls = {}
        if not isinstance(protocol, dict):
            protocol = {}
        if not isinstance(controls.get("base"), dict):
            issues.append("missing_base_control:" + arm)
        elif controls["base"].get("status") != protocol.get("expected_base", "fail"):
            issues.append("unexpected_base_control:" + arm)
        if (protocol.get("require_reference_control") is not False
                and not isinstance(controls.get("reference"), dict)):
            issues.append("missing_reference_control:" + arm)
        elif "reference" in controls and (not isinstance(controls["reference"], dict) or
                                             controls["reference"].get("status") != "pass"):
            issues.append("unexpected_reference_control:" + arm)
        order, hashes = report.get("candidate_order"), report.get("candidate_hashes")
        valid_order = (isinstance(order, list) and bool(order) and
                       all(isinstance(key, str) for key in order) and len(order) == len(set(order)))
        if (not valid_order or not isinstance(hashes, dict) or
                any(not _sha(hashes.get(key)) for key in order)):
            issues.append("missing_candidate_identity:" + arm)
        comparability = report.get("comparability")
        if not isinstance(comparability, dict) or any(not _sha(comparability.get(key)) for key in COMPARABILITY_FIELDS):
            issues.append("missing_frozen_comparability:" + arm)
        if not _sha(report.get("evaluation_protocol_sha256")) or not _sha(report.get("evaluation_sha256")):
            issues.append("missing_evaluation_protocol:" + arm)
        checkout_hashes = report.get("checkout_sha256")
        if (not valid_order or not isinstance(checkout_hashes, dict) or
                any(not _sha(checkout_hashes.get(key)) for key in ["base"] + order) or
                ("reference" in controls and not _sha(checkout_hashes.get("reference")))):
            issues.append("missing_checkout_binding:" + arm)
        candidates = report.get("candidate_results")
        if (not valid_order or not isinstance(candidates, dict) or set(candidates) != set(order) or
                any(not isinstance(value, dict) or value.get("status") not in {"pass", "fail", "unknown"}
                    for value in candidates.values())):
            issues.append("missing_candidate_evaluation:" + arm)
        elif report.get("controls_valid") is True:
            statuses = [candidates[key]["status"] for key in order]
            pool = True if "pass" in statuses else False if all(status == "fail" for status in statuses) else None
            if "pool_contains_successful_candidate" not in report or report["pool_contains_successful_candidate"] is not pool:
                issues.append("inconsistent_pool_outcome:" + arm)
            for field, outcome in (("selected", "selection_success"), ("recommendation", "recommendation_success")):
                candidate = report.get(field)
                if field not in report or candidate is not None and candidate not in candidates:
                    issues.append("invalid_" + field + ":" + arm)
                else:
                    value = None if candidate is None else {"pass": True, "fail": False, "unknown": None}[candidates[candidate]["status"]]
                    if outcome not in report or report[outcome] is not value:
                        issues.append("inconsistent_" + outcome + ":" + arm)
    if issues:
        return issues
    first = reports[0]
    for field in ("candidate_order", "candidate_hashes", "checkout_sha256", "evaluation_protocol_sha256", "evaluation_sha256"):
        if any(report[field] != first[field] for report in reports[1:]):
            issues.append("mismatched_" + field)
    for field in COMPARABILITY_FIELDS:
        if any(report["comparability"][field] != first["comparability"][field] for report in reports[1:]):
            issues.append("mismatched_" + field)
    # The common pool is independently evaluated in each arm. Contradictions
    # must not be averaged into an apparent method effect.
    if any(report.get("pool_contains_successful_candidate") != first.get("pool_contains_successful_candidate")
           for report in reports[1:]):
        issues.append("inconsistent_pool_evaluation")
    if not issues:
        outcomes = [{key: value.get("status") for key, value in report.get("candidate_results", {}).items()}
                    for report in reports]
        if any(outcomes[0] != outcome for outcome in outcomes[1:]):
            issues.append("inconsistent_candidate_evaluation")
    return issues


def aggregate(records: Iterable[dict], required_arms: Iterable[str] = ARMS,
              expected_cases: Iterable[str] | None = None) -> dict:
    """Aggregate rows {case_id, arm, evaluation: evaluate(...) result}.

    Only complete, comparable case blocks enter paired metrics. A false result
    means a completed failing assertion; null remains outside the known-outcome
    denominator. Abstentions and fallback recommendations are reported apart.
    Supply expected_cases to expose cases missing from every arm; the observed
    records alone cannot identify a wholly absent case.
    """
    if isinstance(required_arms, str):
        raise ValueError("required_arms_must_be_sequence")
    required_arms = tuple(required_arms)
    if not required_arms or len(set(required_arms)) != len(required_arms):
        raise ValueError("required_arms_must_be_unique_and_nonempty")
    grouped: dict[str, dict[str, list[dict]]] = defaultdict(lambda: defaultdict(list))
    malformed_rows = []
    ignored_arms = Counter()
    for index, row in enumerate(records):
        if (not isinstance(row, dict) or not isinstance(row.get("case_id"), str) or
                not row["case_id"] or not isinstance(row.get("arm"), str) or
                not isinstance(row.get("evaluation"), dict)):
            malformed_rows.append(index)
            continue
        if row["arm"] not in required_arms:
            ignored_arms[row["arm"]] += 1
            continue
        report = row["evaluation"]
        if report.get("case_id") not in (None, row["case_id"]) or report.get("arm") not in (None, row["arm"]):
            malformed_rows.append(index)
            continue
        grouped[row["case_id"]][row["arm"]].append(report)
    observed_count = len(grouped)
    if expected_cases is not None:
        if isinstance(expected_cases, str):
            raise ValueError("expected_cases_must_be_sequence")
        expected_cases = tuple(expected_cases)
        if (any(not isinstance(case, str) or not case for case in expected_cases) or
                len(set(expected_cases)) != len(expected_cases)):
            raise ValueError("expected_cases_must_be_unique_nonempty_strings")
        for case in expected_cases:
            grouped[case]
    excluded, included, by_arm = [], [], {arm: [] for arm in required_arms}
    for case_id, arms in sorted(grouped.items()):
        issues = (["case_outside_expected_manifest"] if expected_cases is not None and case_id not in expected_cases
                  else _case_issues(arms, required_arms))
        if issues:
            excluded.append({"case_id": case_id, "reasons": issues})
            continue
        included.append(case_id)
        for arm in required_arms:
            by_arm[arm].append(arms[arm][0])
    metrics = {}
    for arm, reports in by_arm.items():
        pool_successful = [report for report in reports if report.get("pool_contains_successful_candidate") is True]
        metrics[arm] = {
            "comparable_cases": len(reports),
            "pool_contains_successful_candidate": _metric(reports, "pool_contains_successful_candidate"),
            "selection_success": _metric(reports, "selection_success"),
            "selection_success_given_pool_success": _metric(pool_successful, "selection_success"),
            "recommendation_success": _metric(reports, "recommendation_success"),
            "abstentions": sum(report.get("selected") is None for report in reports),
            "pool_successful_abstentions": sum(report.get("selected") is None for report in pool_successful),
            "fallback_recommendations": sum(report.get("selected") is None and report.get("recommendation") is not None
                                            for report in reports),
        }
    def paired_metrics(field):
        paired = []
        for left, right in combinations(required_arms, 2):
            pairs = list(zip(by_arm[left], by_arm[right]))
            eligible = [(a[field], b[field]) for a, b in pairs
                        if type(a.get(field)) is bool and type(b.get(field)) is bool]
            paired.append({"left": left, "right": right, "metric": field, "denominator": len(eligible),
                           "left_wins": sum(a and not b for a, b in eligible),
                           "right_wins": sum(b and not a for a, b in eligible),
                           "both_succeed": sum(a and b for a, b in eligible),
                           "both_fail": sum(not a and not b for a, b in eligible),
                           "unknown_or_abstaining_pairs": len(pairs) - len(eligible)})
        return paired
    return {"schema_version": 1, "scope": "paired supplied independent-suite evaluations only",
            "required_arms": list(required_arms), "cases_observed": observed_count,
            "cases_expected": len(expected_cases) if expected_cases is not None else None,
            "comparable_cases": len(included), "included_cases": included,
            "excluded_cases": excluded, "malformed_row_indices": malformed_rows,
            "ignored_arms": dict(ignored_arms), "arms": metrics,
            "paired": paired_metrics("selection_success"),
            "paired_recommendations": paired_metrics("recommendation_success"),
            "denominator_rule": "Only complete comparable case blocks; unknown outcomes are excluded from known-outcome rates and counted separately."}


evaluate_comparison = aggregate
