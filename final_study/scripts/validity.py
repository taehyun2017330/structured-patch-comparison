"""Validity audit (evaluation only): run each arm's final tests on the developer fix. A test that fails on the developer
fix has an expected value the fix does not satisfy. Reports, per generator and arm, the share of admitted and of
withheld tests that pass on the developer fix, counting only tests that ran to a verdict there."""
import json, glob, collections, math, pathlib
import sys as _sys, pathlib as _pl; _sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1])); import paths as _P
HERE = pathlib.Path(__file__).resolve().parents[1]
R = str(_P.RUNS)
GEN = {"Sonnet": ["pilot", "heldout", "ext", "heldout_r2", "heldout_r3", "pair3_sonnet", "pair4_sonnet"],
       "Qwen": ["pilot_qwen", "heldout_qwen", "ext_qwen", "pair2_qwen", "pair3_qwen", "pair4_qwen"],
       "Devstral": ["heldout_devstral-small"], "gpt-oss": ["heldout_gpt-oss-120b"]}
BAD = {"collect_error", "timeout", "crash", "apply_error", None}


def wilson(k, n, z=1.96):
    if not n: return (None, None)
    p = k / n; d = 1 + z * z / n; c = p + z * z / (2 * n); r = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return (round(100 * (c - r) / d, 1), round(100 * (c + r) / d, 1))


out = {}
for g, sps in GEN.items():
    c = collections.defaultdict(lambda: [0, 0])  # (arm, admitted?) -> [pass, total]
    for sp in sps:
        for f in glob.glob(f"{R}/{sp}/*/result.json"):
            r = json.load(open(f))
            for a, rec in r["arms"].items():
                adm = set(rec.get("admitted") or [])
                for fn, per in (rec.get("gold") or {}).items():
                    st = (per.get("gold") or [{}])[0].get("status")
                    if st in BAD:
                        continue
                    k = (a, fn in adm); c[k][0] += st == "pass"; c[k][1] += 1
    out[g] = {f"{a} {'admitted' if adm else 'withheld'}": {"pass": v[0], "n": v[1], "pct": round(100 * v[0] / v[1], 1) if v[1] else None,
                                                          "ci": wilson(*v)} for (a, adm), v in sorted(c.items())}
(HERE / "results" / "validity.json").write_text(json.dumps(out, indent=1))
for g, v in out.items():
    print(g); [print("  ", k, x["pass"], "/", x["n"], x["pct"], x["ci"]) for k, x in v.items()]
