"""Contamination probe: given only the issue text (no code), ask the generator for the patch the maintainers merged.
Score = similarity of changed lines to the developer (gold) patch vs to each candidate. High gold similarity with no
code context suggests memorization. Evaluation-only; uses the same subscription-only CLI path as the main study."""
import concurrent.futures as cf, difflib, json, pathlib, re, subprocess, sys
import sys as _sys, pathlib as _pl; _sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1])); import paths as _P
HERE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import run_issue as RI

PROMPT = """Below is a GitHub issue from the {repo} repository. Without any other context, write the unified diff
that the maintainers merged to fix it, as exactly as you can recall or infer. Return only one ```diff block.

{issue}
"""


def changed(p):
    return [re.sub(r"\s+", " ", l[1:].strip()) for l in (p or "").splitlines()
            if l.startswith(("+", "-")) and not l.startswith(("+++", "---")) and l[1:].strip()]


def sim(a, b):
    return difflib.SequenceMatcher(None, changed(a), changed(b), autojunk=False).ratio()


cases = {json.loads(l)["instance_id"]: json.loads(l) for l in open(HERE / "data" / "cases.jsonl")}
inst = {json.loads(l)["instance_id"]: json.loads(l) for l in open(HERE / "data" / "swebench_verified.jsonl")}
ids = [i.strip() for i in open(HERE / "data" / "heldout_ids.txt") if i.strip() and cases[i.strip()]["n_correct"] == 1]
RI.assert_subscription()
out_dir = (_P.RUNS / "contamination")
out_dir.mkdir(parents=True, exist_ok=True)


def one(iid):
    acct = {"tokens": 0, "calls": 0, "list_usd": 0.0, "skipped": []}
    d = out_dir / iid; d.mkdir(exist_ok=True)
    txt = RI.llm(PROMPT.format(repo=inst[iid]["repo"], issue=inst[iid]["problem_statement"][:12000]), acct, "probe", d)
    m = re.findall(r"```diff\s*\n(.*?)```", txt or "", re.S)
    guess = m[-1] if m else ""
    c = cases[iid]["candidates"]
    return {"instance_id": iid, "sim_gold": round(sim(guess, inst[iid]["patch"]), 3),
            "sim_C1": round(sim(guess, c[0]["patch"]), 3), "sim_C2": round(sim(guess, c[1]["patch"]), 3),
            "sim_correct_cand": round(sim(guess, next(x["patch"] for x in c if x["resolved"])), 3),
            "sim_wrong_cand": round(sim(guess, next(x["patch"] for x in c if not x["resolved"])), 3),
            "tokens": acct["tokens"]}


with cf.ThreadPoolExecutor(4) as ex:
    res = list(ex.map(one, ids))
import statistics as st
summ = {k: round(st.mean(r[k] for r in res), 3) for k in ["sim_gold", "sim_correct_cand", "sim_wrong_cand"]}
summ["n"] = len(res)
summ["gold_sim_ge_0.8"] = sum(r["sim_gold"] >= 0.8 for r in res)
summ["gold_sim_ge_0.5"] = sum(r["sim_gold"] >= 0.5 for r in res)
summ["closer_to_correct_than_wrong"] = sum(r["sim_correct_cand"] > r["sim_wrong_cand"] for r in res)
(HERE / "results" / "contamination_probe.json").write_text(json.dumps({"summary": summ, "per_issue": res}, indent=1))
print(json.dumps(summ, indent=1))
