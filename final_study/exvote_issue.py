"""Model-free baseline: run the repository's EXISTING tests near the changed code on all five patches
(C1, C2 and the three voter systems) and vote. No model calls.

Test files are chosen by name only (test files whose name matches a changed module, or that mention it), never from
SWE-bench's hidden FAIL_TO_PASS / PASS_TO_PASS lists. Caveat: hidden PASS_TO_PASS tests are existing tests, so this
baseline can partly see what the labels check.

Usage: python exvote_issue.py <instance_id> <out_dir>
Writes <out_dir>/exvote.json with per-patch outcomes for every test id."""
import json, os, pathlib, re, sys, time
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import run_issue as RI

MAX_FILES = 3
RUN_TIMEOUT = 600


def touched(patch):
    return [f for f in re.findall(r"^diff --git a/(\S+)", patch, re.M)
            if f.endswith(".py") and not re.search(r"(^|/)tests?/|test_[^/]*\.py$|conftest", f)]


def pick_test_files(box, files, repo):
    picks = []
    for f in files:
        base = pathlib.Path(f).stem
        if base == "__init__":
            base = pathlib.Path(f).parent.name
        rc, out, _ = box.sh(f"git ls-files | grep -E '(^|/)test_{base}\\.py$|(^|/)tests/{base}/tests\\.py$|(^|/){base}/tests\\.py$' | head -3")
        cand = [l for l in out.split() if l]
        if not cand:  # test files that mention the module name, most mentions first
            rc, out, _ = box.sh(f"git grep -c -w '{base}' -- '*test*.py' | sort -t: -k2 -nr | head -3 | cut -d: -f1")
            cand = [l for l in out.split() if l]
        for c in cand:
            if c not in picks:
                picks.append(c)
    return picks[:MAX_FILES]


def run_tests(box, repo, files):
    if repo == "django/django":
        labels = [re.sub(r"^tests/", "", f)[:-3].replace("/", ".") for f in files if f.startswith("tests/")]
        if not labels:
            return {}
        rc, out, err = box.sh(f"cd tests && timeout {RUN_TIMEOUT} python runtests.py --verbosity 2 --parallel 1 {' '.join(labels)} 2>&1",
                              timeout=RUN_TIMEOUT + 60)
        res = {}
        for m in re.finditer(r"^(test\w*) \(([\w.]+)\)[^\n]*?\.\.\. ?(?:\n[^\n]*?)?(ok|FAIL|ERROR|skipped|expected failure|unexpected success)",
                             out, re.M):
            res[f"{m.group(2)}::{m.group(1)}"] = {"ok": "pass", "skipped": "skip", "expected failure": "pass"}.get(m.group(3), "fail")
        return res
    if repo == "sympy/sympy":  # SymPy's own runner (no pytest in its environment)
        res = {}
        for f in files:
            rc, out, err = box.sh(f"timeout {RUN_TIMEOUT} bin/test -C --verbose {f} 2>&1", timeout=RUN_TIMEOUT + 60)
            for m in re.finditer(r"^(test_\w+)\s+(ok|F|E|f|X|s|w)\b", out, re.M):
                res[f"{f}::{m.group(1)}"] = {"ok": "pass", "f": "pass", "s": "skip", "w": "skip"}.get(m.group(2), "fail")
        return res
    rc, out, err = box.sh(f"timeout {RUN_TIMEOUT} python -m pytest -rA -q -p no:cacheprovider {' '.join(files)} 2>&1",
                          timeout=RUN_TIMEOUT + 60)
    res = {}
    for m in re.finditer(r"^(PASSED|FAILED|ERROR|SKIPPED|XFAIL|XPASS) (\S+)", out, re.M):
        res[m.group(2)] = {"PASSED": "pass", "SKIPPED": "skip", "XFAIL": "pass"}.get(m.group(1), "fail")
    return res


def main(iid, out):
    out = pathlib.Path(out); out.mkdir(parents=True, exist_ok=True)
    if (out / "exvote.json").exists():
        return
    try:
        os.mkdir(out / ".claim")
    except FileExistsError:
        return
    case = next(json.loads(l) for l in open(RI.CASES) if json.loads(l)["instance_id"] == iid)
    inst = next(json.loads(l) for l in open(RI.VERIFIED) if json.loads(l)["instance_id"] == iid)
    patches = {c["id"]: c["patch"] for c in case["candidates"]}
    for k, v in enumerate(case["voters"], 1):
        patches[f"V{k}"] = v["patch"]
    tmp = out / "tmp"; tmp.mkdir(exist_ok=True)
    box = RI.Box(iid); t0 = time.time()
    try:
        box.start()
        files = pick_test_files(box, sorted({f for p in patches.values() for f in touched(p)}), inst["repo"])
        results, applied = {}, {}
        for pid, patch in patches.items():
            ok = box.checkout(pid, patch, tmp); applied[pid] = ok
            results[pid] = run_tests(box, inst["repo"], files) if ok else {}
        rec = {"instance_id": iid, "repo": inst["repo"], "test_files": files, "applied": applied, "results": results,
               "labels": {c["id"]: c["resolved"] for c in case["candidates"]}, "n_correct": case["n_correct"],
               "seconds": round(time.time() - t0, 1), "image": box.image}
        (out / "exvote.json").write_text(json.dumps(rec))
        print(iid, "files", files, {k: len(v) for k, v in results.items()}, flush=True)
    finally:
        box.stop()
        if not (out / "exvote.json").exists():
            os.rmdir(out / ".claim")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
