"""Replay one recorded issue end to end, with no model calls and no containers.
Shows the two candidates, each method's tests, the reviewer's decisions, the test results on both candidates, the pick,
and the hidden-test label. Usage: python scripts/demo_issue.py [split] [instance_id]
Default: heldout django__django-11333, the example in the talk and the report."""
import json, re, sys, textwrap, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1])); import paths as _P

split = sys.argv[1] if len(sys.argv) > 1 else "heldout"
iid = sys.argv[2] if len(sys.argv) > 2 else "django__django-11333"
r = json.loads((_P.RUNS / split / iid / "result.json").read_text())


def failed(runs):  # a test counts against a candidate if any of its runs did not pass
    return any(x["status"] != "pass" for x in runs)


NAMES = {"B1": "issue-only tests", "B2": "both-patch tests", "P": "justified tests (ours)"}
full = {c: re.sub(r"^\d+_", "", r["systems"][c]) for c in ("C1", "C2")}  # drop the submission date
short = {c: full[c].split("-")[0] for c in ("C1", "C2")}  # e.g. Agentless, OpenHands
short = {c: v[0].upper() + v[1:] for c, v in short.items()}
if short["C1"] == short["C2"]:
    short = {"C1": "first", "C2": "second"}
print(f"Issue {iid} ({split} split)")
for c in ("C1", "C2"):
    print(f"  {short[c]} patch ({full[c]}): hidden tests say {'correct' if r['labels'][c] else 'wrong'}")
for arm in ("B1", "B2", "P"):
    a = r["arms"].get(arm)
    if not a:
        continue
    print(f"\n=== {NAMES[arm]}: {a['acct']['calls']} model calls, {a['acct']['tokens']:,} tokens")
    fails = {"C1": 0, "C2": 0}
    for rv in a["review"]:
        name, kept = rv["name"], rv["decision"] == "ADMIT"
        res = a["final"].get(name, {})
        line = "  ".join(f"{short[c]} {'FAIL' if failed(res[c]) else 'pass'}" for c in ("C1", "C2") if c in res)
        print(f"  [{'kept' if kept else 'dropped'}] {name}: {line or 'not run'}")
        if not kept:
            print(textwrap.indent(textwrap.fill("reviewer: " + rv["reason"], 100), "      "))
        if kept:
            for c in fails:
                if c in res and failed(res[c]):
                    fails[c] += 1
    pick = "C2" if fails["C2"] < fails["C1"] else "C1"
    tie = " (a tie, so the first patch)" if fails["C1"] == fails["C2"] else ""
    ok = "right" if r["labels"][pick] else "wrong"
    print(f"  kept tests failed: {short['C1']} {fails['C1']}, {short['C2']} {fails['C2']}  ->  chooses {short[pick]}{tie}, which is {ok}")
