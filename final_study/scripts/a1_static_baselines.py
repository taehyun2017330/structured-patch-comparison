"""A1: label-free, model-free selection baselines on ALL eligible pairs.
B0  : fixed order (C1 = lower patch hash).
SIM : patch-consensus -- choose the candidate whose changed lines agree most with the
      3 other systems' patches (Agentless-style majority idea, no execution).
Accuracy = selected candidate resolves (official hidden tests)."""
import json, pathlib, re, difflib, math, random

ROOT = pathlib.Path(__file__).resolve().parents[1]


def changed(p):
    out = []
    for l in p.splitlines():
        if l.startswith(("+++", "---")):
            continue
        if l.startswith(("+", "-")) and l[1:].strip():
            out.append(l[0] + re.sub(r"\s+", " ", l[1:].strip()))
    return out


def sim(a, b):
    return difflib.SequenceMatcher(None, changed(a), changed(b), autojunk=False).ratio()


def sel_sim(case):
    c1, c2 = case["candidates"]
    vs = [v["patch"] for v in case["voters"]]
    if not vs:
        return "C1"
    s1 = sum(sim(c1["patch"], v) for v in vs) / len(vs)
    s2 = sum(sim(c2["patch"], v) for v in vs) / len(vs)
    return "C2" if s2 > s1 + 1e-9 else "C1"


def wilson(k, n, z=1.96):
    if n == 0:
        return (None, None)
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    r = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return (round((c - r) / d, 3), round((c + r) / d, 3))


cases = [json.loads(l) for l in open(ROOT / "data" / "cases.jsonl")]
cases = [c for c in cases if c["exclusion"] is None]
res = {}
for name, f in {"B0": lambda c: "C1", "SIM": sel_sim}.items():
    per = {}
    for k in (0, 1, 2):
        sub = [c for c in cases if c["n_correct"] == k]
        hits = sum(next(x for x in c["candidates"] if x["id"] == f(c))["resolved"] for c in sub)
        per[str(k)] = {"n": len(sub), "correct": hits, "acc": round(hits / len(sub), 3), "ci95": wilson(hits, len(sub))}
    tot = sum(v["correct"] for v in per.values())
    res[name] = {"by_n_correct": per, "overall_acc": round(tot / len(cases), 3)}
# oracle and which system wins on exactly-one
one = [c for c in cases if c["n_correct"] == 1]
winner = {}
for c in one:
    s = next(x["system"] for x in c["candidates"] if x["resolved"])
    winner[s] = winner.get(s, 0) + 1
res["oracle_overall_acc"] = round(sum(c["n_correct"] > 0 for c in cases) / len(cases), 3)
res["exactly_one_winner_system"] = winner
res["n_eligible"] = len(cases)
# also per split for the 1-correct stratum
for sp in ("pilot", "heldout"):
    sub = [c for c in one if c.get("split") == sp]
    res[f"SIM_{sp}_one_correct"] = sum(next(x for x in c["candidates"] if x["id"] == sel_sim(c))["resolved"] for c in sub), len(sub)
    res[f"B0_{sp}_one_correct"] = sum(c["candidates"][0]["resolved"] for c in sub), len(sub)
json.dump(res, open(ROOT / "results" / "a1_static_baselines.json", "w"), indent=2)
print(json.dumps(res, indent=2))
