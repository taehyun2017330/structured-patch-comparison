"""Pooled P - B2 estimate over every decisive issue run with every generator (exploratory).
CI by cluster bootstrap over (pair, instance) so that the same issue run by several generators is not counted as
independent; also the per-generator breakdown and the exact sign test on pooled discordant issues."""
import json, math, pathlib, random, collections
HERE = pathlib.Path(__file__).resolve().parents[1]
o = json.loads((HERE / "results" / "selection_results.json").read_text())
GEN = {"heldout": "Sonnet", "ext": "Sonnet", "pair3_sonnet": "Sonnet", "pair4_sonnet": "Sonnet",
       "heldout_qwen": "Qwen", "pilot_qwen": "Qwen", "ext_qwen": "Qwen", "pair2_qwen": "Qwen", "pair3_qwen": "Qwen", "pair4_qwen": "Qwen",
       "heldout_devstral-small": "Devstral", "heldout_gpt-oss-120b": "gpt-oss"}
rows = [r for r in o["rows"] if r["split"] in GEN and r["n_correct"] == 1]
def pairkey(sp): return sp.split("_")[0] if sp.startswith("pair") else "pair1"
clusters = collections.defaultdict(list)
for r in rows:
    clusters[(pairkey(r["split"]), r["instance_id"])].append(int(r["correct"]["P"]) - int(r["correct"]["B2"]))
keys = list(clusters)
def est(ks):
    v = [d for k in ks for d in clusters[k]]; return 100 * sum(v) / len(v)
point = est(keys)
rng = random.Random(0); boots = sorted(est([rng.choice(keys) for _ in keys]) for _ in range(5000))
w = sum(int(r["correct"]["P"]) > int(r["correct"]["B2"]) for r in rows); l = sum(int(r["correct"]["P"]) < int(r["correct"]["B2"]) for r in rows)
n = w + l; p = min(1, 2 * sum(math.comb(n, i) for i in range(min(w, l) + 1)) / 2 ** n)
per = collections.defaultdict(lambda: [0, 0, 0])
for r in rows:
    g = GEN[r["split"]]; per[g][0] += 1; per[g][1] += r["correct"]["P"]; per[g][2] += r["correct"]["B2"]
out = {"issue_runs": len(rows), "distinct_issues": len(keys), "P_minus_B2_pts": round(point, 2),
       "ci95_cluster_bootstrap": [round(boots[125], 2), round(boots[4874], 2)], "discordant": [w, l], "p_sign": round(p, 3),
       "per_generator": {g: {"n": v[0], "P": v[1], "B2": v[2]} for g, v in per.items()}}
(HERE / "results" / "pooled.json").write_text(json.dumps(out, indent=1)); print(json.dumps(out, indent=1))
