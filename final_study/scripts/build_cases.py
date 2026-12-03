"""Build the candidate-pair case table and the pilot / held-out splits.

Pair: Agentless-1.5 (Claude-3.5-Sonnet) vs OpenHands-CodeAct-2.1 (Claude-3.5-Sonnet),
real public SWE-bench Verified submissions. Voters (for the consensus baselines):
SWE-agent, AutoCodeRover, Moatless. Labels = official per-patch SWE-bench reports
(hidden FAIL_TO_PASS + PASS_TO_PASS). Labels are never shown to any generator/reviewer.
"""
import hashlib, json, os, pathlib, random, re
import sys as _sys, pathlib as _pl; _sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1])); import paths as _P

ROOT = pathlib.Path(__file__).resolve().parents[1]
PATCHES = _P.PATCHES
AGL, OH = "20241202_agentless-1.5_claude-3.5-sonnet-20241022", "20241029_OpenHands-CodeAct-2.1-sonnet-20241022"
SWA, ACR, MOA = ("20250225_sweagent_claude-3-7-sonnet", "20250122_autocoderover-v2.1-claude-3-5-sonnet-20241022",
                 "20250611_moatless_claude-4-sonnet-20250514")
# Exploratory extra pairs (PAIRN=2,3,4); default = the pre-registered Agentless vs OpenHands pair.
PAIRS = {"2": ([SWA, MOA], [AGL, OH, ACR]), "3": ([SWA, AGL], [OH, ACR, MOA]), "4": ([OH, MOA], [AGL, SWA, ACR])}
PN = os.environ.get("PAIRN") or ("2" if os.environ.get("PAIR2") == "1" else "")
PAIR2 = bool(PN)
PAIR, VOTERS = PAIRS[PN] if PN else ([AGL, OH], [SWA, ACR, MOA])
SUFFIX = f"_pair{PN}" if PN else ""
SEED = 20261202
N_PILOT = {1: 12, 2: 6, 0: 6}
N_HELD = {1: 36, 2: 12, 0: 12}


def load(sysname, iid):
    d = PATCHES / sysname / iid
    p, r = d / "patch.diff", d / "report.json"
    if not p.exists() or not r.exists():
        return None
    patch = p.read_text(errors="replace")
    j = json.loads(r.read_text())
    rep = j.get(iid, j)  # some systems store a flat report (SWE-agent), others keyed by instance id
    return {"patch": patch, "resolved": bool(rep.get("resolved", False)),
            "applied": bool(rep.get("patch_successfully_applied", True))}


def norm(p):
    lines = [l for l in p.splitlines() if l.startswith(("+", "-")) and not l.startswith(("+++", "---"))]
    return re.sub(r"\s+", "", "\n".join(lines))


def touches_tests(p):
    files = re.findall(r"^diff --git a/(\S+)", p, re.M)
    return [f for f in files if re.search(r"(^|/)(tests?|testing)/|test_[^/]*\.py$|_test\.py$", f)]


rows = []
for line in open(ROOT / "data" / "swebench_verified.jsonl"):
    inst = json.loads(line)
    iid = inst["instance_id"]
    cands = [load(s, iid) for s in PAIR]
    excl = None
    if any(c is None for c in cands):
        excl = "missing_patch"
    elif any(not c["patch"].strip() for c in cands):
        excl = "empty_patch"
    elif norm(cands[0]["patch"]) == norm(cands[1]["patch"]):
        excl = "identical_patches"
    voters = {s: load(s, iid) for s in VOTERS}
    row = {"instance_id": iid, "repo": inst["repo"], "exclusion": excl}
    if cands[0] and cands[1]:
        # fixed, label-blind candidate order: by patch hash
        named = sorted(zip(PAIR, cands), key=lambda t: hashlib.sha256(t[1]["patch"].encode()).hexdigest())
        row["candidates"] = [{"id": f"C{k+1}", "system": s, "patch": c["patch"], "resolved": c["resolved"],
                              "test_files_touched": touches_tests(c["patch"])} for k, (s, c) in enumerate(named)]
        row["n_correct"] = sum(c["resolved"] for c in cands)
        row["voters"] = [{"system": s, "patch": v["patch"], "resolved": v["resolved"]}
                         for s, v in voters.items() if v and v["patch"].strip()]
    rows.append(row)

eligible = [r for r in rows if r["exclusion"] is None]
rng = random.Random(SEED)
by = {k: [r for r in eligible if r["n_correct"] == k] for k in (0, 1, 2)}
for k in by:
    rng.shuffle(by[k])
for k in (0, 1, 2):
    for j, r in enumerate(by[k]):
        r["split"] = "pilot" if j < N_PILOT[k] else ("heldout" if j < N_PILOT[k] + N_HELD[k] else "unused")

if PAIR2:  # all decisive issues; no pilot/held-out split
    for r in eligible:
        r["split"] = f"pair{PN}" if r["n_correct"] == 1 else "unused"
out = ROOT / "data" / f"cases{SUFFIX}.jsonl"
with open(out, "w") as f:
    for r in rows:
        f.write(json.dumps(r) + "\n")
stats = {"total": len(rows), "excluded": {}, "eligible_by_n_correct": {k: len(v) for k, v in by.items()},
         "pilot": sum(r.get("split") == "pilot" for r in rows), "heldout": sum(r.get("split") == "heldout" for r in rows)}
for r in rows:
    if r["exclusion"]:
        stats["excluded"][r["exclusion"]] = stats["excluded"].get(r["exclusion"], 0) + 1
json.dump(stats, open(ROOT / "results" / f"cases_stats{SUFFIX}.json", "w"), indent=2)
if PAIR2:
    (ROOT / "data" / f"pair{PN}_ids.txt").write_text("\n".join(r["instance_id"] for r in eligible if r["n_correct"] == 1) + "\n")
print(json.dumps(stats, indent=2))
