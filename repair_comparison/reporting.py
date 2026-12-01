"""Record-linked accounting; no generated-test result is an independent oracle."""
from __future__ import annotations

import csv
import hashlib
import json
import random
from pathlib import Path

LEDGERS = ("cases.jsonl", "contrasts.jsonl", "plans.jsonl", "reviews.jsonl", "raw_runs.jsonl",
           "selections.jsonl", "usage.jsonl", "independent_evaluation.jsonl", "audit_labels.jsonl",
           "versions.jsonl", "test_versions.jsonl", "suite_changes.jsonl", "citation_resolutions.jsonl", "model_calls.jsonl", "events.jsonl", "interventions.jsonl", "isolation.jsonl", "exclusions.jsonl")
GENERATED_ARMS = ("B1", "B2", "P", "A")


def read_json(path, default=None):
    path = Path(path)
    return json.loads(path.read_text()) if path.exists() else default


def rid(row):
    for key in ("id", "execution_id", "review_id", "selection_id", "evaluation_id", "version_id", "test_version_id", "run_id", "issue_id"):
        if row.get(key):
            return str(row[key])
    return "unidentified:" + hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()[:16]


def load_records(root):
    """Read public/result ledgers only. Never traverse evaluator_only directories."""
    root = Path(root)
    records = {name: [] for name in LEDGERS}
    locations, seen = {}, {}
    for path in sorted(root.rglob("*.jsonl")):
        if path.name not in records or "evaluator_only" in path.parts or any(x in path.parts for x in ("per_case_reports", "audit_packets")):
            continue
        for number, text in enumerate(path.read_text().splitlines(), 1):
            if not text.strip():
                continue
            row = json.loads(text)
            key = (path.name, rid(row))
            if key not in seen:
                records[path.name].append(row)
                seen[key] = row
            location = f"{path.relative_to(root)}:{number}"
            for alias in {rid(row), *(str(row[key]) for key in ("issue_id", "run_id", "contrast_id", "plan_id", "test_id", "version_id", "test_version_id", "review_id", "selection_id", "evaluation_id") if row.get(key))}:
                locations.setdefault(alias, []).append(location)
    runs = []
    for path in sorted(root.rglob("run.json")):
        if "evaluator_only" not in path.parts:
            row = read_json(path)
            row.setdefault("_path", str(path.parent.relative_to(root)))
            runs.append(row)
            locations.setdefault(rid(row), []).append(str(path.relative_to(root)))
    records["versions.jsonl"] = list({rid(r): r for r in records["versions.jsonl"] + records["test_versions.jsonl"]}.values())
    records["runs"] = runs
    records["locations"] = locations
    records["manifest"] = read_json(root / "execution_manifest.json", {})
    for index, entry in enumerate(records["manifest"].get("planned_runs", [])):
        identity = entry.get("run_id") if isinstance(entry, dict) else entry
        if identity: locations.setdefault(identity, []).append(f"execution_manifest.json#/planned_runs/{index}")
    records["protocol"] = read_json(root / "protocol.json", {})
    return records


def _pool(evaluations, issue, order):
    labels = {row["candidate_id"]: row for row in evaluations if row.get("issue_id") == issue and row.get("candidate_id") in order}
    complete = len(labels) == len(order) and all(row.get("complete") is True for row in labels.values())
    if not complete:
        return "incomplete", labels
    outcomes = [row.get("status") for row in labels.values()]
    if any(x not in ("success", "failure") for x in outcomes):
        return "incomplete", labels
    successes = outcomes.count("success")
    return ("both_successful" if successes == len(order) else "neither_successful" if successes == 0 else "mixed"), labels



def _completed_recommendation(selection, runs):
    run = runs.get(selection.get("run_id"), {})
    return (run.get("status") in ("complete", "completed")
            and selection.get("run_status", run.get("status")) in ("complete", "completed")
            and selection.get("status") != "inconclusive"
            and selection.get("recommendation") is not None
            and not selection.get("administrative_fallback"))


def _test_supported(selection, runs):
    return (_completed_recommendation(selection, runs)
            and selection.get("status") == "unique_survivor"
            and not selection.get("used_fallback")
            and bool(selection.get("matrix"))
            and all(_stable_matrix_item(item) for item in selection["matrix"])
            and bool(selection.get("rejected", selection.get("eliminated", {}))))


def _stable_matrix_item(item):
    outcomes = item.get("outcomes", {})
    return (bool(outcomes) and all(value in ("pass", "fail") for value in outcomes.values())
            and (item.get("original") is None or item["original"].get("status") in ("pass", "fail")))


def _proxy_rejection(selection, runs, labels):
    return (_completed_recommendation(selection, runs)
            and any(_stable_matrix_item(item) and any(outcome == "fail" and labels.get(candidate, {}).get("status") == "failure"
                    for candidate, outcome in item.get("outcomes", {}).items()) for item in selection.get("matrix", [])))


def _selection_cells(add, condition, selections, runs, planned_ids, attempted_ids, planned, actual, pools, all_selections):
    by_run = {selection.get("run_id"): selection for selection in selections}
    metadata = {r.get("run_id", rid(r)): r for r in planned + actual}
    completed = [run for run in planned_ids if run in by_run and _completed_recommendation(by_run[run], runs)]
    supported = [run for run in completed if _test_supported(by_run[run], runs)]
    ordinary = [run for run in completed if by_run[run].get("used_fallback")]
    administrative = [run for run in planned_ids if by_run.get(run, {}).get("administrative_fallback")]
    invalid_admin = [run for run in administrative if runs.get(run, {}).get("status") not in ("complete", "completed")]
    complete_pools = [run for run in planned_ids if pools.get(metadata.get(run, {}).get("issue_id"), ("incomplete", {}))[0] != "incomplete"]

    def successful(run, field="recommendation"):
        selection = by_run.get(run, {})
        labels = pools.get(metadata.get(run, {}).get("issue_id"), ("incomplete", {}))[1]
        return labels.get(selection.get(field), {}).get("status") == "success"

    for metric, numerator in (("completed_recommendations", completed), ("test_supported_selections", supported),
                              ("ordinary_fallbacks", ordinary), ("administrative_fallbacks", administrative),
                              ("invalid_run_administrative_fallbacks", invalid_admin)):
        add(3, metric, condition, numerator, planned_ids, note="Planned plus unplanned attempted runs; missing and failed attempts remain in the denominator.")
    add(3, "completed_recommendations_per_attempt", condition, [run for run in completed if run in attempted_ids], attempted_ids)
    success = [run for run in completed if run in complete_pools and successful(run)]
    add(3, "completed_recommendation_success", condition, success, complete_pools, [run for run in planned_ids if run not in complete_pools],
        note="Successful completed recommendations per planned/attempted run with a fully evaluated pool. Ordinary fallback outcomes count here and are reported separately; administrative fallbacks never count.")
    add(3, "test_supported_selection_success", condition, [run for run in supported if run in complete_pools and successful(run)], complete_pools,
        [run for run in planned_ids if run not in complete_pools], note="Successful unique-survivor selections supported by reviewed final test evidence. No fallback credit.")
    for label, subset, field in (("completed_recommendation", completed, "recommendation"),
                                 ("test_supported", supported, "recommendation"),
                                 ("ordinary_fallback", ordinary, "recommendation"),
                                 ("administrative_fallback", administrative, "administrative_fallback"),
                                 ("invalid_run_administrative_fallback", invalid_admin, "administrative_fallback")):
        assessable = [run for run in subset if run in complete_pools]
        add(3, label + "_outcome_success", condition, [run for run in assessable if successful(run, field)], assessable,
            [run for run in subset if run not in assessable], note="Outcome within this explicitly named decision class; not the overall method success rate.")
    for pool_name, metric in (("mixed", "mixed_pool_completed_recommendation_success"), (None, "conditional_completed_recommendation_success")):
        denominator = [run for run in complete_pools if pools[metadata[run]["issue_id"]][0] == pool_name] if pool_name else [run for run in complete_pools if pools[metadata[run]["issue_id"]][0] in ("mixed", "both_successful")]
        add(3, metric, condition, [run for run in success if run in denominator], denominator)
    for status in ("unique_survivor", "tie", "no_survivors", "no_valid_tests", "inconclusive", "existing_tests_only"):
        add(3, status, condition, [run for run in planned_ids if by_run.get(run, {}).get("status") == status], planned_ids)
    add(3, "fallback_frequency", condition, ordinary, planned_ids, note="Completed ordinary fallback only; administrative fallbacks are separate.")
    for component in ("E1", "E2", "E3"):
        for status in ("success", "failure", "incomplete"):
            matching = [run for run in completed if pools.get(metadata[run]["issue_id"], ("incomplete", {}))[1].get(by_run[run]["recommendation"], {}).get("components", {}).get(component, {}).get("status", "incomplete") == status]
            add(3, component + "_" + status, condition, matching, completed, note="Completed recommendations only; no administrative candidate substitution.")
    for comparator in ("B0", "B2"):
        if condition == comparator: continue
        comparisons = {(s.get("issue_id"), s.get("repetition")): s for s in all_selections if s.get("condition") == comparator}
        transitions = {key: [] for key in ("changed_to_success", "changed_to_failure", "unchanged", "unresolved")}
        for run in planned_ids:
            selection = by_run.get(run, {})
            meta = metadata.get(run, {})
            other = comparisons.get((meta.get("issue_id"), meta.get("repetition")))
            label = pools.get(meta.get("issue_id"), ("incomplete", {}))[1].get(selection.get("recommendation"), {})
            if run not in completed or not other or not _completed_recommendation(other, runs) or not label.get("complete"):
                key = "unresolved"
            else:
                key = "unchanged" if selection["recommendation"] == other["recommendation"] else "changed_to_" + label.get("status", "unresolved")
            transitions[key if key in transitions else "unresolved"].append(run)
        for key, ids in transitions.items(): add(3, key + "_vs_" + comparator, condition, ids, planned_ids)


def _issue_metrics(rows, runs, planned, issue_orders, pools):
    output = []
    metadata = {r.get("run_id", rid(r)): r for r in planned + list(runs.values())}
    selections = {r.get("run_id"): r for r in rows["selections.jsonl"]}
    for condition in ("B0", "B1", "B2", "P", "A"):
        for issue in sorted(issue_orders):
            run_ids = [identity for identity, row in metadata.items() if row.get("condition") == condition and row.get("issue_id") == issue]
            if not run_ids: continue
            pool_status, labels = pools[issue]
            assessable = pool_status != "incomplete"
            completed = [run for run in run_ids if run in selections and _completed_recommendation(selections[run], runs)]
            success = [run for run in completed if assessable and labels.get(selections[run]["recommendation"], {}).get("status") == "success"]
            supported = [run for run in success if _test_supported(selections[run], runs)]
            proxy = [run for run in completed if assessable and _proxy_rejection(selections[run], runs, labels)]
            denominator = run_ids if assessable else []
            output.append({"issue_id": issue, "condition": condition, "pool_status": pool_status,
                "completed_recommendation_success": len(success) / len(denominator) if denominator else None,
                "test_supported_selection_success": len(supported) / len(denominator) if denominator else None,
                "useful_rejection_proxy": len(proxy) / len(denominator) if denominator else None,
                "success_numerator_ids": success, "test_supported_numerator_ids": supported, "proxy_numerator_ids": proxy,
                "completed_recommendation_run_ids": completed,
                "ordinary_fallback_run_ids": [run for run in completed if selections[run].get("used_fallback")],
                "administrative_fallback_run_ids": [run for run in run_ids if selections.get(run, {}).get("administrative_fallback")],
                "denominator_ids": denominator, "excluded_incomplete_ids": run_ids if not assessable else [],
                "planned_run_ids": [r.get("run_id") for r in planned if r.get("issue_id") == issue and r.get("condition") == condition]})
    return output

def compute_metrics(records, schema_version=2):
    """Every metric retains numerator/denominator IDs and excluded/missing IDs."""
    if schema_version not in (1, 2):
        raise ValueError("Unsupported report metric schema")
    cells = []
    manifest = records["manifest"]
    planned = manifest.get("planned_runs", [])
    planned = [r if isinstance(r, dict) else {"run_id": r} for r in planned]
    runs = {r.get("run_id", rid(r)): r for r in records["runs"]}
    attempted = manifest.get("attempted_runs", list(runs))
    attempted_ids = {r.get("run_id", rid(r)) if isinstance(r, dict) else r for r in attempted}
    rows = records

    def add(table, metric, condition, numerator, denominator, exclusions=(), value=None, unit="fraction", note=""):
        ns, ds, es = list(numerator), list(denominator), list(exclusions)
        cells.append({"cell_id": f"t{table}:{condition}:{metric}", "table": table, "condition": condition,
                      "metric": metric, "numerator": len(ns), "denominator": len(ds),
                      "value": (len(ns) / len(ds) if ds else None) if value is None else value,
                      "unit": unit, "numerator_ids": ns, "denominator_ids": ds, "exclusion_ids": es, "note": note})

    cases = rows["cases.jsonl"]
    eligible = [rid(r) for r in cases if r.get("eligible") is True or r.get("status") == "eligible"]
    add(1, "eligible_issues", "all", eligible, [rid(r) for r in cases], [rid(r) for r in cases if rid(r) not in eligible])
    cohorts = ["development", "final", "synthetic"]
    if any(r.get("cohort") == "curated_development" for r in cases):
        cohorts.append("curated_development")
    for cohort in cohorts:
        add(1, "cohort_" + cohort, "all", [rid(r) for r in cases if r.get("cohort") == cohort], [rid(r) for r in cases])
    reasons = sorted({r.get("exclusion_reason", r.get("reason", "unspecified")) for r in cases if r.get("eligible") is False})
    for reason in reasons:
        add(1, "excluded:" + reason, "all", [rid(r) for r in cases if r.get("eligible") is False and r.get("exclusion_reason", r.get("reason", "unspecified")) == reason], [rid(r) for r in cases])
    issue_orders = {}
    for run in list(runs.values()) + planned:
        if run.get("issue_id") and run.get("candidate_order"):
            issue_orders.setdefault(run["issue_id"], run["candidate_order"])
    pool_info = {issue: _pool(rows["independent_evaluation.jsonl"], issue, order) for issue, order in issue_orders.items()}
    for status in ("both_successful", "mixed", "neither_successful", "incomplete"):
        add(1, "pool_" + status, "all", [i for i, (s, _) in pool_info.items() if s == status], list(pool_info))
    complete_pool_ids = [i for i, (s, _) in pool_info.items() if s != "incomplete"]
    viable = [i for i, (s, _) in pool_info.items() if s in ("mixed", "both_successful")]
    add(1, "available_success_ceiling", "all", viable, complete_pool_ids, [i for i in pool_info if i not in complete_pool_ids])
    for condition in ("B0", "B1", "B2", "P", "A"):
        cp = [r for r in planned if r.get("condition") == condition]
        cr = [r for r in runs.values() if r.get("condition") == condition]
        cs = [r for r in rows["selections.jsonl"] if r.get("condition") == condition]
        run_ids = [r.get("run_id", rid(r)) for r in cr]
        planned_ids = [r.get("run_id", rid(r)) for r in cp] or run_ids
        if not planned_ids and not cr and condition == "A":
            continue
        if schema_version >= 2:
            planned_ids = list(dict.fromkeys(planned_ids + run_ids))
        attempted_condition = [i for i in planned_ids if i in attempted_ids]
        add(2, "attempted_runs", condition, attempted_condition, planned_ids, [i for i in planned_ids if i not in attempted_ids])
        if schema_version >= 2:
            add(2, "invalid_runs", condition, [r.get("run_id", rid(r)) for r in cr if r.get("status") not in ("completed", "complete")], attempted_condition)
            add(2, "missing_run_records", condition, [i for i in attempted_condition if i not in runs], attempted_condition)
        add(2, "completed_runs", condition, [r.get("run_id", rid(r)) for r in cr if r.get("status") in ("completed", "complete")], attempted_condition)
        tests = [r for r in rows["versions.jsonl"] if r.get("run_id") in run_ids]
        # Engine final_tests are authoritative if no separate version ledger exists.
        if not tests:
            tests = [dict(t, run_id=r.get("run_id")) for r in cr for t in r.get("final_tests", [])]
        trids = [rid(r) for r in tests]
        reviews = [r for r in rows["reviews.jsonl"] if r.get("run_id") in run_ids]
        executions = [r for r in rows["raw_runs.jsonl"] if r.get("run_id") in run_ids]
        reviewed = {r.get("test_version_id", r.get("version_id")) for r in reviews}
        add(2, "reviewed_test_versions", condition, [rid(t) for t in tests if t.get("test_version_id", t.get("version_id")) in reviewed], trids)
        executed = {r.get("test_version_id") for r in executions}
        add(2, "executable_test_versions", condition, [rid(t) for t in tests if t.get("test_version_id", t.get("version_id")) in executed and any(e.get("test_version_id") == t.get("test_version_id", t.get("version_id")) and e.get("status") in ("pass", "fail") for e in executions)], trids)
        valid_checks = [rid(e) for e in executions if e.get("valid") is True and e.get("reach_verified") is True and e.get("observation_verified") is True]
        add(2, "reach_observation_checks", condition, valid_checks, [rid(e) for e in executions])
        stable, distinguish, distinguishing_tests, shared_defect_tests, no_valid, incomplete, rejection_proxy, audited_rejections, successful_tested, false_rejected = [], [], [], [], [], [], set(), set(), [], []
        # Conservatively demand two independent reviewers for every finding
        # contributing to a recommendation that differs from frozen first choice.
        changing_versions = {version for selection in cs
                             if (selection.get("recommendation") or selection.get("administrative_fallback") or selection.get("fallback_recommendation")) != (selection.get("candidate_order") or [None])[0]
                             for versions in selection.get("rejected", selection.get("eliminated", {})).values() for version in versions}
        grouped_audits = {}
        for label in rows["audit_labels.jsonl"]:
            if label.get("producer") == "human" and label.get("independent") is True:
                grouped_audits.setdefault(label.get("test_version_id"), []).append(label)
        audited_tests = set()
        for version, labels in grouped_audits.items():
            reviewer_ids = {label.get("reviewer_id") for label in labels if label.get("reviewer_id") and label.get("verdict") == "valid"}
            required = 2 if version in changing_versions else 1
            if len(reviewer_ids) >= required and all(label.get("verdict") == "valid" and label.get("disagreement_resolved", True) for label in labels):
                audited_tests.add(version)
        sampled = {r.get("test_version_id") for r in rows["audit_labels.jsonl"] if r.get("producer") == "human"}
        for selection in cs:
            if selection.get("status") == "no_valid_tests": no_valid.append(rid(selection))
            if selection.get("status") == "inconclusive": incomplete.append(rid(selection))
            if schema_version >= 2 and not _completed_recommendation(selection, runs):
                continue
            issue, run = selection.get("issue_id"), selection.get("run_id")
            pool_status, labels = pool_info.get(issue, ("incomplete", {}))
            for item in selection.get("matrix", []):
                version = item["test_version_id"]
                outcomes = item["outcomes"]
                if outcomes and all(s in ("pass", "fail") for s in outcomes.values()) and (item.get("original") is None or item["original"]["status"] != "unknown"):
                    stable.append(version)
                if version in stable and "pass" in outcomes.values() and "fail" in outcomes.values():
                    distinguish.append(issue); distinguishing_tests.append(version)
                if version in stable and outcomes and all(value == "fail" for value in outcomes.values()): shared_defect_tests.append(version)
                if version in stable and runs.get(run, {}).get("status") in ("complete", "completed") and pool_status != "incomplete" and any(s == "fail" and labels.get(c, {}).get("status") == "failure" for c, s in outcomes.items()):
                    rejection_proxy.add(issue)
                    if version in audited_tests: audited_rejections.add(issue)
            for candidate, evaluation in labels.items():
                known_tested = any(m.get("outcomes", {}).get(candidate) in ("pass", "fail") for m in selection.get("matrix", []))
                if evaluation.get("status") == "success" and evaluation.get("complete") and known_tested:
                    instance = f"{run}:{candidate}"
                    records["locations"].setdefault(instance, sorted(set(records["locations"].get(rid(selection), []) + records["locations"].get(rid(evaluation), []))))
                    successful_tested.append(instance)
                    if candidate in selection.get("rejected", selection.get("eliminated", {})): false_rejected.append(instance)
        attempted_issues = sorted({r.get("issue_id") for r in cr + (cp if schema_version >= 2 else []) if r.get("issue_id")})
        assessable_issues = [i for i in attempted_issues if i in complete_pool_ids]
        admitted_versions = {r.get("test_version_id") for r in reviews if r.get("verdict", r.get("status")) in ("admit", "admitted")}
        add(2, "admitted_test_versions", condition, sorted(admitted_versions), trids)
        final_tests = [test for run in cr for test in run.get("final_tests", [])]
        add(2, "final_test_functions", condition, [rid(t) for t in final_tests], run_ids, value=len(final_tests), unit="functions")
        add(2, "final_behavioral_properties", condition, [rid(t) for t in final_tests], run_ids, value=sum(t.get("property_count", len(t.get("properties", []))) for t in final_tests), unit="properties")
        add(2, "stable_test_versions", condition, sorted(set(stable)), trids)
        add(2, "distinguishing_test_versions", condition, sorted(set(distinguishing_tests)), sorted(set(stable)))
        add(2, "shared_failure_test_versions", condition, sorted(set(shared_defect_tests)), sorted(set(stable)), note="Both candidates fail a reviewed stable test; independently supported defect status remains separate.")
        add(2, "distinction_rate", condition, sorted(set(distinguish)), attempted_issues, note="Repeated generations are grouped within issue; distinctions are not correctness labels.")
        add(2, "audited_valid_test_versions", condition, sorted(audited_tests.intersection({t.get("test_version_id", t.get("version_id")) for t in tests})), sorted(sampled.intersection({t.get("test_version_id", t.get("version_id")) for t in tests})), note="Human-audited subset only; empty denominator means unavailable.")
        add(2, "useful_rejection_proxy", condition, sorted(rejection_proxy), assessable_issues, [i for i in attempted_issues if i not in assessable_issues], note="Online admission plus independent candidate failure; not independent human validity.")
        add(2, "useful_rejection_audited", condition, sorted(audited_rejections), assessable_issues, note="Missing human audit prevents a full audited-validity claim.")
        add(2, "zero_valid_test_runs", condition, no_valid, [rid(s) for s in cs])
        add(2, "incomplete_selections", condition, incomplete, [rid(s) for s in cs])
        add(2, "apparent_false_rejection_rate", condition, false_rejected, successful_tested)
        if condition == "P":
            contrasts = [r for r in rows["contrasts.jsonl"] if r.get("run_id") in run_ids]
            add(2, "proposed_contrasts", condition, [rid(r) for r in contrasts], run_ids, unit="contrasts_per_run")
        if schema_version == 1:
            eligible_selection, success, conditional, conditional_success, mixed, mixed_success = [], [], [], [], [], []
            for selection in cs:
                issue = selection.get("issue_id")
                pool_status, labels = pool_info.get(issue, ("incomplete", {}))
                recommendation = selection.get("recommendation") or selection.get("administrative_fallback") or selection.get("fallback_recommendation")
                successful = labels.get(recommendation, {}).get("status") == "success"
                if pool_status != "incomplete":
                    eligible_selection.append(rid(selection))
                    if successful: success.append(rid(selection))
                    if pool_status in ("mixed", "both_successful"):
                        conditional.append(rid(selection))
                        if successful: conditional_success.append(rid(selection))
                    if pool_status == "mixed":
                        mixed.append(rid(selection))
                        if successful: mixed_success.append(rid(selection))
            add(3, "all_pool_recommendation_success", condition, success, eligible_selection, [rid(s) for s in cs if rid(s) not in eligible_selection], note="Includes deterministic and administrative fallbacks; incomplete pools excluded explicitly.")
            add(3, "conditional_selection_success", condition, conditional_success, conditional)
            add(3, "mixed_pool_selection_success", condition, mixed_success, mixed)
            for status in ("unique_survivor", "tie", "no_survivors", "no_valid_tests", "inconclusive", "existing_tests_only"):
                add(3, status, condition, [rid(s) for s in cs if s.get("status") == status], [rid(s) for s in cs])
            add(3, "fallback_frequency", condition, [rid(s) for s in cs if s.get("used_fallback") or s.get("administrative_fallback")], [rid(s) for s in cs])
            for component in ("E1", "E2", "E3"):
                for status in ("success", "failure", "incomplete"):
                    matching = []
                    for selection in cs:
                        rec = selection.get("recommendation") or selection.get("administrative_fallback") or selection.get("fallback_recommendation")
                        labels = pool_info.get(selection.get("issue_id"), ("incomplete", {}))[1]
                        if labels.get(rec, {}).get("components", {}).get(component, {}).get("status", "incomplete") == status: matching.append(rid(selection))
                    add(3, component + "_" + status, condition, matching, [rid(s) for s in cs])
            for comparator in ("B0", "B2"):
                if condition == comparator: continue
                comparisons = { (s.get("issue_id"), s.get("repetition")): s for s in rows["selections.jsonl"] if s.get("condition") == comparator}
                transitions = {x: [] for x in ("changed_to_success", "changed_to_failure", "unchanged", "unresolved")}
                for selection in cs:
                    other = comparisons.get((selection.get("issue_id"), selection.get("repetition")))
                    sr = selection.get("recommendation") or selection.get("administrative_fallback") or selection.get("fallback_recommendation")
                    br = (other or {}).get("recommendation") or (other or {}).get("administrative_fallback") or (other or {}).get("fallback_recommendation")
                    label = pool_info.get(selection.get("issue_id"), ("incomplete", {}))[1].get(sr, {})
                    key = "unresolved" if not other or not label.get("complete") else "unchanged" if sr == br else "changed_to_" + label.get("status", "unresolved")
                    transitions[key if key in transitions else "unresolved"].append(rid(selection))
                for key, ids in transitions.items(): add(3, key + "_vs_" + comparator, condition, ids, [rid(s) for s in cs])
        else:
            _selection_cells(add, condition, cs, runs, planned_ids, attempted_condition, cp, cr, pool_info, rows["selections.jsonl"])
        usage = [r for r in rows["usage.jsonl"] if r.get("run_id") in run_ids]
        # Cumulative provider counters are snapshots, never summed per call.
        final_usage = {}
        for entry in sorted(usage, key=lambda r: (r.get("timestamp", ""), rid(r))):
            final_usage[entry.get("run_id")] = entry
        for run in cr:
            if run.get("run_id") not in final_usage and "usage" in run:
                counters = dict(run["usage"])
                if counters.get("accounting_kind") == "no_generation":
                    counters.update({field: 0 for field in ("input_tokens", "output_tokens", "reasoning_tokens", "cached_input_tokens")})
                final_usage[run.get("run_id")] = {"id": rid(run), "run_id": run.get("run_id"), "cumulative": counters}
        for measure, field, multiplier in (("per_million_tokens", "reported_tokens", 1000000), ("per_dollar", "reported_cost_usd", 1)):
            counters = [r.get("cumulative", r) for r in final_usage.values()]
            quantities = [r.get(field) for r in counters]
            measured = bool(quantities) and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in quantities)
            total_resource = sum(quantities) if measured else None
            for label, findings in (("proxy", rejection_proxy), ("audited", audited_rejections)):
                add(4, "useful_rejection_" + label + "_" + measure, condition, sorted(findings), [rid(r) for r in final_usage.values()],
                    value=len(findings) * multiplier / total_resource if measured and total_resource > 0 else "unknown", unit=measure,
                    note="Issue-level useful rejection evidence divided by all measured generation, analysis and review usage; resource denominator=" + str(total_resource))
        aliases = {"model_calls": "calls", "cost_usd": "reported_cost_usd"}
        for field in ("model_calls", "input_tokens", "output_tokens", "reasoning_tokens", "cached_input_tokens", "cost_usd", "elapsed_seconds", "subprocess_count", "review_seconds"):
            values, known, unknown = [], [], []
            candidates = usage if field in ("elapsed_seconds", "review_seconds") else list(final_usage.values())
            for entry in candidates:
                counters = entry.get("cumulative", entry)
                value = entry.get(field) if field in ("elapsed_seconds", "review_seconds") else counters.get(field, counters.get(aliases.get(field)))
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    values.append(value); known.append(rid(entry))
                else: unknown.append(rid(entry))
            total = sum(values) if candidates and not unknown else "unknown"
            add(4, field, condition, known, [rid(r) for r in candidates], unknown, value=total, unit="sum", note="Final cumulative counters per run; unknown provider fields are never zero.")
        for cap in sorted({k for r in cr for k in r.get("budgets", r.get("budget_caps", {}))}):
            cap_records = [r for r in cr if cap in r.get("budgets", r.get("budget_caps", {}))]
            cap_values = [r.get("budgets", r.get("budget_caps", {}))[cap] for r in cap_records]
            add(4, "cap_" + cap, condition, [rid(r) for r in cap_records], run_ids, value=cap_values[0] if cap_values and len(set(cap_values)) == 1 else json.dumps(cap_values), unit="per_run_cap")
        timed = [r for r in cr if isinstance(r.get("elapsed_seconds"), (int, float))]
        add(4, "generation_wall_seconds", condition, [rid(r) for r in timed], run_ids, [rid(r) for r in cr if r not in timed], value=sum(r["elapsed_seconds"] for r in timed) if len(timed) == len(cr) and cr else "unknown", unit="seconds")
        review_calls = [r for r in rows["model_calls.jsonl"] if r.get("run_id") in run_ids and r.get("phase") == "review"]
        add(4, "review_model_requests", condition, [rid(r) for r in review_calls], run_ids, value=len(review_calls), unit="count")
        if schema_version == 1:
            add(4, "executed_subprocesses", condition, [rid(e) for e in executions], run_ids, value=len(executions), unit="count")
        else:
            add(4, "worker_executions", condition, [rid(e) for e in executions], run_ids, value=len(executions), unit="count")
            charged = [execution.get("process_count", 1) for execution in executions]
            valid_counts = all(type(count) is int and count >= 1 for count in charged)
            add(4, "controlled_process_launches", condition, [rid(e) for e in executions], run_ids,
                value=sum(charged) if valid_counts else "unknown", unit="count",
                note="Worker plus helper-controlled launch attempts, including conservative upper-bound charges when receipts are missing. Legacy records without process_count charge one worker. Compiler-internal descendants are not counted.")
    if complete_pool_ids:
        expected = sum(sum(v.get("status") == "success" for v in pool_info[i][1].values()) / len(pool_info[i][1]) for i in complete_pool_ids) / len(complete_pool_ids)
        add(3, "uniform_random_expectation", "all", [rid(e) for e in rows["independent_evaluation.jsonl"] if e.get("complete") and e.get("status") == "success"], [rid(e) for e in rows["independent_evaluation.jsonl"] if e.get("complete")], value=expected, note="Mean within issue, then across issues; no model simulation.")
    if schema_version == 1:
        # Repetitions are averaged within issue before paired method comparisons.
        issue_averages = []
        for condition in ("B0", "B1", "B2", "P", "A"):
            for issue in sorted(issue_orders):
                selections = [r for r in rows["selections.jsonl"] if r.get("condition") == condition and r.get("issue_id") == issue]
                if not selections: continue
                pool_status, labels = pool_info[issue]
                fully_assessable = pool_status != "incomplete"
                chosen_success, proxy_rejections = [], []
                for selection in selections:
                    recommended = selection.get("recommendation") or selection.get("administrative_fallback") or selection.get("fallback_recommendation")
                    if fully_assessable and labels.get(recommended, {}).get("status") == "success": chosen_success.append(rid(selection))
                    if fully_assessable and any(outcome == "fail" and labels.get(candidate, {}).get("status") == "failure" for test in selection.get("matrix", []) for candidate, outcome in test.get("outcomes", {}).items()): proxy_rejections.append(rid(selection))
                denominator = [rid(r) for r in selections] if fully_assessable else []
                issue_averages.append({"issue_id": issue, "condition": condition, "pool_status": pool_status,
                    "selection_success": len(chosen_success) / len(denominator) if denominator else None,
                    "useful_rejection_proxy": len(proxy_rejections) / len(denominator) if denominator else None,
                    "success_numerator_ids": chosen_success, "proxy_numerator_ids": proxy_rejections,
                    "denominator_ids": denominator, "excluded_incomplete_ids": [rid(r) for r in selections] if not fully_assessable else [],
                    "planned_run_ids": [r.get("run_id") for r in planned if r.get("issue_id") == issue and r.get("condition") == condition]})
    else:
        issue_averages = _issue_metrics(rows, runs, planned, issue_orders, pool_info)
    settings = {"unit": "paired issue; generation repetitions averaged within issue", "seed": 0,
                "iterations": 2000, "minimum_issues_for_interval": 8, **records["protocol"].get("aggregation", {})}
    # Bounded offline statistics; changing defaults requires a new frozen protocol.
    iterations = min(max(int(settings.get("iterations", 2000)), 1), 10000)
    minimum = max(int(settings.get("minimum_issues_for_interval", 8)), 2)
    paired = []
    for comparator in ("B0", "B1", "B2"):
        for metric in (("selection_success", "useful_rejection_proxy") if schema_version == 1 else ("completed_recommendation_success", "test_supported_selection_success", "useful_rejection_proxy")):
            left = {r["issue_id"]: r for r in issue_averages if r["condition"] == "P" and r[metric] is not None}
            right = {r["issue_id"]: r for r in issue_averages if r["condition"] == comparator and r[metric] is not None}
            issues = sorted(set(left) & set(right))
            differences = [left[i][metric] - right[i][metric] for i in issues]
            interval = None
            if len(issues) >= minimum:
                rng = random.Random(settings.get("seed", 0))
                boot = sorted(sum(rng.choice(differences) for _ in differences) / len(differences) for _ in range(iterations))
                interval = [boot[int((iterations - 1) * .025)], boot[int((iterations - 1) * .975)]]
            paired.append({"comparison": "P-minus-" + comparator, "metric": metric, "issue_ids": issues,
                "paired_issue_count": len(issues), "mean_difference": sum(differences) / len(differences) if differences else None,
                "exploratory_paired_bootstrap_95_interval": interval,
                "interval_unavailable_reason": None if interval else "too_few_fully_assessable_paired_issues",
                "raw_selection_ids" if schema_version == 1 else "raw_run_ids": {i: {"P": left[i]["denominator_ids"], comparator: right[i]["denominator_ids"]} for i in issues}})
    return {"schema_version": schema_version, "cells": cells, "issue_averages": issue_averages, "paired_issue_comparisons": paired,
            "aggregation_settings": settings, "record_locations": records["locations"], "limitations": ["Integrity does not establish oracle correctness or leak prevention.", "No human audit labels are synthesized.", "Counts and repeated-run results must not be interpreted as independent issue samples."]}


def generate_report(root, schema_version=2):
    root = Path(root)
    records = load_records(root)
    metrics = compute_metrics(records, schema_version=schema_version)
    (root / "issue_level_results.json").write_text(json.dumps({"issue_averages": metrics["issue_averages"], "paired_comparisons": metrics["paired_issue_comparisons"], "settings": metrics["aggregation_settings"]}, indent=2, sort_keys=True) + "\n")
    (root / "report_metrics.json").write_text(json.dumps(metrics, indent=2, sort_keys=True) + "\n")
    with (root / "summary.csv").open("w", newline="") as stream:
        keys = ["cell_id", "table", "condition", "metric", "numerator", "denominator", "value", "unit", "numerator_ids", "denominator_ids", "exclusion_ids", "note"]
        writer = csv.DictWriter(stream, fieldnames=keys)
        writer.writeheader()
        for row in metrics["cells"]:
            writer.writerow({k: json.dumps(row[k]) if isinstance(row[k], list) else row[k] for k in keys})
    escape = lambda x: str(x).replace("_", r"\_").replace("%", r"\%").replace("&", r"\&").replace("#", r"\#")
    lines = [r"\begin{longtable}{llll}", r"Condition & Metric & Numerator/denominator & Value \\"]
    for row in metrics["cells"]:
        lines.append(" & ".join(map(escape, (row["condition"], row["metric"], f'{row["numerator"]}/{row["denominator"]}', row["value"] if row["value"] is not None else "unavailable"))) + r" \\")
    lines.append(r"\end{longtable}")
    (root / "results.tex").write_text("\n".join(lines) + "\n")
    reports = root / "per_case_reports"
    reports.mkdir(exist_ok=True)
    issues = sorted({r.get("issue_id") for r in records["runs"] + records["cases.jsonl"] if r.get("issue_id")})
    for issue in issues:
        safe = hashlib.sha256(issue.encode()).hexdigest()[:12]
        lines = [f"Case: {issue}", "", "Linked evidence; missing records are limitations, not successful results.", ""]
        for name in ("cases.jsonl", "contrasts.jsonl", "plans.jsonl", "versions.jsonl", "reviews.jsonl", "suite_changes.jsonl", "citation_resolutions.jsonl", "raw_runs.jsonl", "selections.jsonl", "independent_evaluation.jsonl", "interventions.jsonl"):
            selected = [r for r in records[name] if r.get("issue_id") == issue]
            lines.extend([name, json.dumps(selected, indent=2, sort_keys=True) if selected else "MISSING / not attempted", ""])
        (reports / f"{safe}.txt").write_text("\n".join(lines))
    packets = root / "audit_packets"
    packets.mkdir(exist_ok=True)
    tests = records["versions.jsonl"] or [t for r in records["runs"] for t in r.get("final_tests", [])]
    for test in tests:
        version = test.get("test_version_id", test.get("version_id"))
        packet_id = hashlib.sha256(str(version).encode()).hexdigest()[:16]
        run = next((r for r in records["runs"] if r.get("run_id") == test.get("run_id")), {})
        inputs = read_json(root / run.get("_path", "") / "inputs.json", {})
        candidate_labels = {candidate: "candidate_" + str(i + 1) for i, candidate in enumerate(sorted(run.get("candidate_order", [])))}
        packet_executions = []
        for execution in records["raw_runs.jsonl"]:
            if execution.get("test_version_id") != version: continue
            packet_executions.append({"code_version": candidate_labels.get(execution.get("candidate_id"), "original"), **{k: execution[k] for k in ("stage", "repeat", "status", "valid", "reach_verified", "observation_verified", "observations", "trace", "operation_counts", "trace_truncated", "capture_scope", "kind") if k in execution}})
        packet = {"audit_packet_id": packet_id, "allowed_public_context": inputs.get("public_context", {}), "execution_observations": packet_executions, "sampling_policy": "all_distinct_versions", "human_labels": "unavailable",
                  "dimensions": ["relevance", "supported_setup", "evidence_supported_expectation", "allows_legitimate_alternatives", "reach_and_observation", "repeatability", "supported_finding"],
                  "test": {k: v for k, v in test.items() if k in ("source", "test_code", "setup", "actions", "observation", "expected_property", "evidence", "evidence_source", "source_sha256", "test_sha256", "property_count", "properties", "trace_targets", "scenario_description")},
                  "required_reviewers_for_recommendation_changing_tests": 2,
                  "note": "Blind packet omits condition, selection and candidate identity. Online LLM admission is not a human label."}
        (packets / f"{packet_id}.json").write_text(json.dumps(packet, indent=2, sort_keys=True) + "\n")
    (packets / "PRIVATE_LINKS.json").write_text(json.dumps({hashlib.sha256(str(t.get("test_version_id", t.get("version_id"))).encode()).hexdigest()[:16]: t.get("test_version_id", t.get("version_id")) for t in tests}, indent=2) + "\n")
    return metrics
