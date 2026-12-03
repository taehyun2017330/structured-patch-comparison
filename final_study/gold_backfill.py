"""Evaluation-only backfill: for a finished issue whose result.json has no developer-patch check,
run each arm's frozen final tests once on the developer patch and store them as arms[a]["gold"].
Usage: python gold_backfill.py <instance_id> <run_dir>   (SEL_CASES selects the case file)"""
import json, os, pathlib, sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import run_issue as RI

iid, out = sys.argv[1], pathlib.Path(sys.argv[2])
res_p = out / "result.json"
if not res_p.exists():
    sys.exit(0)
res = json.loads(res_p.read_text())
if all("gold" in a for a in res["arms"].values() if a.get("module_final")):
    sys.exit(0)
try:
    os.mkdir(out / ".goldclaim")
except FileExistsError:
    sys.exit(0)
inst = next(json.loads(l) for l in open(RI.VERIFIED) if json.loads(l)["instance_id"] == iid)
tmp = out / "tmp"; tmp.mkdir(exist_ok=True)
box = RI.Box(iid)
try:
    box.start()
    ok = box.checkout("gold", inst["patch"], tmp)
    for a, rec in res["arms"].items():
        mod = rec.get("module_final")
        if not mod or not RI.test_names(mod):
            continue
        path = f"/selwork/{a}_gold.py"
        box.put_text(mod, path, tmp)
        rec["gold"] = {fn: {"gold": [box.run_fn(path, fn) if ok else {"status": "apply_error"}]} for fn in RI.test_names(mod)}
    res["gold_backfilled"] = True
    tmp_p = out / "result.json.tmp"
    tmp_p.write_text(json.dumps(res, indent=1)); tmp_p.replace(res_p)
    print(iid, "gold backfilled")
finally:
    box.stop()
    os.rmdir(out / ".goldclaim")
