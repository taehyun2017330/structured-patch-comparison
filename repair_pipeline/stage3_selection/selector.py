"""Conservative selection without treating an unknown as a candidate failure."""

OUTCOMES = frozenset(("pass", "fail", "unknown"))
ADMISSIONS = frozenset(("admitted", "abstain", "rejected"))


def select(candidate_order, test_results):
    """Return evidence selection separately from the frozen order fallback.

    Incomplete tests cannot eliminate a candidate. A survivor with any unresolved
    admitted evidence is not a unique evidence-backed selection. Input order is
    never changed using candidate identity, benchmark labels, or test outcomes.
    """
    if not isinstance(candidate_order, list) or not candidate_order:
        raise ValueError("candidate_order must be a nonempty list")
    if any(not isinstance(cid, str) or not cid for cid in candidate_order):
        raise ValueError("candidate IDs must be nonempty strings")
    if len(set(candidate_order)) != len(candidate_order):
        raise ValueError("candidate_order contains duplicate IDs")
    if not isinstance(test_results, list):
        raise ValueError("test_results must be a list")
    seen = set()
    admitted = []
    ignored = []
    for result in test_results:
        if not isinstance(result, dict):
            raise ValueError("each test result must be an object")
        test_id = result.get("test_id")
        if not isinstance(test_id, str) or not test_id or test_id in seen:
            raise ValueError("test IDs must be nonempty and unique")
        seen.add(test_id)
        admission = result.get("admission")
        if not isinstance(admission, str) or admission not in ADMISSIONS:
            raise ValueError("invalid admission")
        if not isinstance(result.get("completed"), bool):
            raise ValueError("completed must be a boolean")
        outcomes = result.get("outcomes")
        if not isinstance(outcomes, dict) or any(not isinstance(value, str) or value not in OUTCOMES for value in outcomes.values()):
            raise ValueError("outcomes must contain pass, fail, or unknown")
        if set(outcomes) != set(candidate_order):
            raise ValueError("outcomes must contain exactly the candidate IDs")
        if admission == "admitted":
            admitted.append(result)
        else:
            ignored.append({"test_id": test_id, "admission": admission})
    eliminated = {cid: [] for cid in candidate_order}
    unresolved = {cid: [] for cid in candidate_order}
    for result in admitted:
        for cid in candidate_order:
            value = result["outcomes"].get(cid, "unknown") if result["completed"] else "unknown"
            if value == "fail":
                eliminated[cid].append(result["test_id"])
            elif value == "unknown":
                unresolved[cid].append(result["test_id"])
    survivors = [cid for cid in candidate_order if not eliminated[cid]]
    if not admitted:
        status = "no_valid_tests"
    elif any(unresolved[cid] for cid in candidate_order):
        status = "inconclusive"
    elif not survivors:
        status = "no_survivors"
    elif len(survivors) == 1:
        status = "unique_survivor"
    else:
        status = "tie"
    selected = survivors[0] if status == "unique_survivor" else None
    fallback = survivors[0] if status == "tie" else candidate_order[0]
    recommendation = None if status == "inconclusive" else selected or fallback
    return {
        "schema_version": 1,
        "state": status,
        "status": status,
        "selected": selected,
        "selected_candidate": selected,
        "survivors": survivors,
        "eliminated": {cid: ids for cid, ids in eliminated.items() if ids},
        "unresolved": {cid: ids for cid, ids in unresolved.items() if ids},
        "admitted_test_ids": [result["test_id"] for result in admitted],
        "ignored_tests": ignored,
        "fallback_recommendation": fallback,
        "recommendation": recommendation,
        "used_fallback": selected is None and recommendation is not None,
        "fallback_rule": "first_survivor_on_tie_else_first_in_frozen_candidate_order; none_when_inconclusive",
    }
