"""Why did each LLM arm pick wrong on decisive issues? Mechanical categories from the recorded runs.

Categories for a wrong pick (exactly one candidate correct):
  no_tests      - no generated tests at all (generation failed or every call skipped)
  broken        - tests exist but none is usable (all crash the same way on both candidates, or unstable)
  no_separation - usable admitted tests exist but none separates C1/C2 -> fixed-order fallback picked wrong
  withheld      - a usable test separated the candidates *in the right direction* but the reviewer withheld it
  misled        - an admitted test separated the candidates and favored the wrong one
Also: cost (tokens) per correct pick, per arm and split.
"""
import collections, json, pathlib, sys
import sys as _sys, pathlib as _pl; _sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1])); import paths as _P

HERE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
from analyze import usable_tests, select_tests  # noqa

RUNS = _P.RUNS
SPLITS = ["heldout", "pair3_sonnet", "pair4_sonnet", "heldout_qwen", "heldout_devstral-small", "heldout_gpt-oss-120b",
          "ext_qwen", "pair2_qwen", "pair3_qwen", "pair4_qwen"]
ARMS = ["B1", "B2", "P"]


def sep(final, fn):
    return (final[fn]["C1"][0]["status"] == "pass") != (final[fn]["C2"][0]["status"] == "pass")


def favors(final, fn):
    return "C1" if final[fn]["C1"][0]["status"] == "pass" else "C2"


def categorize(r, a):
    rec = r["arms"].get(a, {})
    final = rec.get("final") or {}
    if not final:
        return "no_tests"
    good = next(c for c, ok in r["labels"].items() if ok)
    usable_all = usable_tests(final, list(final))
    if not usable_all:
        return "broken"
    adm = set(rec.get("admitted") or [])
    usable_adm = [fn for fn in usable_all if fn in adm]
    if any(sep(final, fn) and favors(final, fn) != good for fn in usable_adm):
        return "misled"
    if any(sep(final, fn) and favors(final, fn) == good for fn in usable_all if fn not in adm):
        return "withheld"
    return "no_separation"


out = {}
for sp in SPLITS:
    files = sorted((RUNS / sp).glob("*/result.json"))
    if not files:
        continue
    cats = {a: collections.Counter() for a in ARMS}
    cost = {a: [0, 0] for a in ARMS}  # tokens, correct picks (decisive only)
    n = 0
    for f in files:
        r = json.loads(f.read_text())
        if r["n_correct"] != 1:
            continue
        n += 1
        for a in ARMS:
            pick, _ = select_tests(r["arms"].get(a, {}), True)
            ok = r["labels"][pick]
            cost[a][0] += ((r["arms"].get(a) or {}).get("acct") or {}).get("tokens", 0)
            cost[a][1] += ok
            cats[a]["correct" if ok else categorize(r, a)] += 1
    out[sp] = {"n_decisive": n, "categories": {a: dict(cats[a]) for a in ARMS},
               "tokens_per_correct_pick": {a: round(cost[a][0] / max(1, cost[a][1])) for a in ARMS}}

(HERE / "results" / "failure_analysis.json").write_text(json.dumps(out, indent=1))
for sp, v in out.items():
    print(sp, "n=", v["n_decisive"])
    for a in ARMS:
        print("  ", a, v["categories"][a], "tok/correct", v["tokens_per_correct_pick"][a])
