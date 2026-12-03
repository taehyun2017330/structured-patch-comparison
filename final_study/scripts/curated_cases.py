"""Curated cases: Sonnet issues with one correct patch where the methods disagree, with the reason each method
succeeded or failed, taken mechanically from the recorded runs. Writes results/curated_cases.json and a LaTeX table
(results/curated_cases.tex) for the report appendix. Selection is deterministic: issues sorted by id, then up to
MAX per pattern of (B1, B2, P) correctness."""
import collections, json, pathlib, sys
import sys as _sys, pathlib as _pl; _sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1])); import paths as _P
HERE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "scripts"))
from analyze import select_tests, usable_tests
from failure_analysis import categorize, sep, favors

R = _P.RUNS
SPLITS = ["heldout", "pair3_sonnet", "pair4_sonnet"]
ARMS = ["B1", "B2", "P"]
MAX = 3
WHY_WRONG = {"no_tests": "wrote no tests", "broken": "no test ran cleanly",
             "no_separation": "no admitted test told the patches apart, so C1 was chosen",
             "withheld": "the reviewer withheld the test that told them apart",
             "misled": "an admitted test favored the wrong patch"}


def why_right(r, a):
    rec = r["arms"][a]; fin = rec.get("final") or {}
    good = next(c for c, ok in r["labels"].items() if ok)
    tests = [fn for fn in usable_tests(fin, rec.get("admitted") or []) if sep(fin, fn) and favors(fin, fn) == good]
    if tests:
        return f"its test {tests[0]} failed on the wrong patch"
    return "tie, and C1 happened to be correct"


cases = []
for sp in SPLITS:
    for f in sorted((R / sp).glob("*/result.json")):
        r = json.loads(f.read_text())
        if r["n_correct"] != 1:
            continue
        ok = {a: r["labels"][select_tests(r["arms"].get(a, {}), True)[0]] for a in ARMS}
        if len(set(ok.values())) == 1 and not ok["P"]:
            pattern = "all wrong"
        elif len(set(ok.values())) == 1:
            continue
        else:
            pattern = " ".join(a for a in ARMS if ok[a]) + " right"
        cases.append({"split": sp, "instance_id": r["instance_id"], "pattern": pattern, "correct": ok,
                      "why": {a: why_right(r, a) if ok[a] else WHY_WRONG[categorize(r, a)] for a in ARMS}})

picked, n = [], collections.Counter()
for c in cases:
    if n[c["pattern"]] < MAX:
        picked.append(c); n[c["pattern"]] += 1
out = {"n_disagree_or_all_wrong": len(cases), "patterns": dict(collections.Counter(c["pattern"] for c in cases)),
       "picked": picked}
(HERE / "results" / "curated_cases.json").write_text(json.dumps(out, indent=1))

CHECK, CROSS = r"\checkmark", r"$\times$"
esc = lambda s: s.replace("_", r"\_")
SHORT = {"wrote no tests": "no tests", "no test ran cleanly": "broken",
         "no admitted test told the patches apart, so C1 was chosen": "tie",
         "the reviewer withheld the test that told them apart": "withheld",
         "an admitted test favored the wrong patch": "misled",
         "tie, and C1 happened to be correct": "tie"}
short = lambda w: "test" if w.startswith("its test ") else SHORT[w]
rows = []
for c in picked:
    cells = " & ".join((CHECK if c["correct"][a] else CROSS) + " " + short(c["why"][a]) for a in ARMS)
    rows.append("\\texttt{" + esc(c["instance_id"].split("__")[1]) + "} & " + cells + " \\\\")
tex = (r"""\begin{table}[!htbp]
\centering\small
\begin{tabular}{@{}llll@{}}
\toprule
Issue & B1 & B2 & P \\
\midrule
""" + "\n".join(rows) + r"""
\bottomrule
\end{tabular}
\caption{\textbf{Curated cases.} Each row is a Sonnet issue with one correct patch, from the held-out set or the two
other pairs, on which the methods disagree or all choose wrong. The table shows up to three issues per pattern of right
and wrong methods, in order of issue id. A check mark means the method chose the correct candidate and a cross means it
did not. The word gives the reason, taken from the recorded test results. ``test'': an admitted test failed on the
wrong patch. ``tie'': no admitted test told the patches apart, so C1 was chosen. ``withheld'': the reviewer withheld
the test that told the patches apart. ``misled'': an admitted test failed on the correct patch. ``broken'': no test ran
cleanly. ``no tests'': the model wrote no tests.}
\label{tab:curated}
\end{table}
""")
(HERE / "results" / "curated_cases.tex").write_text(tex)
print(json.dumps(out["patterns"], indent=1), len(picked))
for c in picked:
    print(c["instance_id"], c["pattern"], c["why"])
