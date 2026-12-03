"""Re-run recorded final tests of issues originally executed on the official Docker Hub image on Epoch AI's GHCR
rebuild, and compare per-test outcomes (orig, C1, C2). No model calls."""
import json, pathlib, sys, random
import sys as _sys, pathlib as _pl; _sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1])); import paths as _P
HERE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import run_issue as RI
R = (_P.RUNS / "heldout")
cases = {json.loads(l)["instance_id"]: json.loads(l) for l in open(HERE / "data" / "cases.jsonl")}
done = [f for f in sorted(R.glob("*/result.json")) if "ghcr" not in json.loads(f.read_text()).get("image", "")]
random.Random(7).shuffle(done)
agree = total = 0; details = []
tmp = pathlib.Path("/tmp/tbanerje/imgeq"); tmp.mkdir(parents=True, exist_ok=True)
for f in done[:10]:
    r = json.loads(f.read_text()); iid = r["instance_id"]
    C = {c["id"]: c["patch"] for c in cases[iid]["candidates"]}
    box = RI.Box(iid); box.images = box.images[:1]  # GHCR only
    try:
        box.start()
        for v, patch in (("orig", None), ("C1", C["C1"]), ("C2", C["C2"])):
            ok = box.checkout(v, patch, tmp)
            for a, rec in r["arms"].items():
                mod = rec.get("module_final")
                if not mod: continue
                path = f"/selwork/{a}_eq.py"; box.put_text(mod, path, tmp)
                for fn in RI.test_names(mod):
                    old = (rec.get("final", {}).get(fn, {}).get(v) or [{}])[0].get("status")
                    new = box.run_fn(path, fn)["status"] if ok else "apply_error"
                    total += 1; agree += old == new
                    if old != new: details.append([iid, a, fn, v, old, new])
    finally:
        box.stop()
    print(iid, agree, total, flush=True)
out = {"issues": 10, "test_runs": total, "same_outcome": agree, "differences": details}
(HERE / "results" / "image_equivalence.json").write_text(json.dumps(out, indent=1))
print(json.dumps(out, indent=1))
