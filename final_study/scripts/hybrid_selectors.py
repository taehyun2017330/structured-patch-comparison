"""Exploratory selectors built from recorded executions (no new runs): tests first, behavioral vote when the
tests tie; and majority over the three LLM arms' picks. Evaluated on decisive issues."""
import json, pathlib, sys
import sys as _sys, pathlib as _pl; _sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1])); import paths as _P
HERE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
from analyze import select_tests, select_vote

RUNS = _P.RUNS
GROUPS = {"sonnet_heldout": ["heldout"], "qwen_all": ["heldout_qwen", "pilot_qwen", "ext_qwen", "pair2_qwen", "pair3_qwen", "pair4_qwen"],
          "devstral_heldout": ["heldout_devstral-small"], "gptoss_heldout": ["heldout_gpt-oss-120b"]}


def hybrid(rec, admitted_only):
    pick, info = select_tests(rec, admitted_only)
    if not info["fallback"]:
        return pick
    vpick, vinfo = select_vote(rec)
    return vpick


out = {}
for g, sps in GROUPS.items():
    rows = []
    for sp in sps:
        for f in (RUNS / sp).glob("*/result.json"):
            r = json.loads(f.read_text())
            if r["n_correct"] == 1:
                rows.append(r)
    if not rows:
        continue
    acc = {}
    for a in ["B1", "B2", "P"]:
        acc[f"{a}"] = sum(r["labels"][select_tests(r["arms"].get(a, {}), True)[0]] for r in rows)
        acc[f"{a}+vote"] = sum(r["labels"][hybrid(r["arms"].get(a, {}), True)] for r in rows)
        acc[f"{a}-norev+vote"] = sum(r["labels"][hybrid(r["arms"].get(a, {}), False)] for r in rows)
    maj = 0
    for r in rows:
        picks = [select_tests(r["arms"].get(a, {}), True)[0] for a in ["B1", "B2", "P"]]
        maj += r["labels"][max(set(picks), key=picks.count)]
    acc["majority(B1,B2,P)"] = maj
    out[g] = {"n": len(rows), "correct": acc}
(HERE / "results" / "hybrid_selectors.json").write_text(json.dumps(out, indent=1))
print(json.dumps(out, indent=1))
