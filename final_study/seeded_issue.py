"""Seeded faults (evaluation only, no model calls): mutate the developer fix, then check which arms' admitted tests
catch each mutant. A mutant is caught when a test passes on the developer fix and fails or errors on the mutant.

Mutants change one added line of the developer patch (non-test .py files) with one operator: flip a comparison,
swap and/or, drop a `not`, flip True/False, add 1 to an integer constant, or replace a simple statement with `pass`. Up to MAX_MUTANTS per issue, chosen in
a fixed order. Mutants that do not compile are dropped.

Task line: <runs>/seeded/<split>|<cases file>|<instance_id>   (the arms' tests are read from <runs>/<split>/<id>)
Usage: python seeded_issue.py <instance_id> <out_dir>"""
import json, os, pathlib, re, sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import run_issue as RI

MAX_MUTANTS = 4
OPS = [(r"==", "!="), (r"!=", "=="), (r"<=", "<"), (r">=", ">"), (r"(?<![<>=!])<(?![<=])", "<="),
       (r"(?<![<>=!-])>(?![>=])", ">="), (r"\band\b", "or"), (r"\bor\b", "and"), (r"\bnot\s+", ""),
       (r"\bTrue\b", "False"), (r"\bFalse\b", "True"), (r"(?<![\w.])(\d+)(?![\w.])", None)]


def mutants(patch):
    lines = patch.splitlines(keepends=True)
    cur, cands = None, []
    for i, l in enumerate(lines):
        m = re.match(r"^\+\+\+ b/(\S+)", l)
        if m:
            f = m.group(1)
            cur = f if f.endswith(".py") and not re.search(r"(^|/)tests?/|test_[^/]*\.py$", f) else None
            continue
        if cur and l.startswith("+") and not l.startswith("+++"):
            code = l[1:]
            if not code.strip() or code.strip().startswith("#"):
                continue
            strings = [(m.start(), m.end()) for m in re.finditer(r"'[^'\\]*(?:\\.[^'\\]*)*'|\"[^\"\\]*(?:\\.[^\"\\]*)*\"", code)]
            in_str = lambda p: any(a <= p < b for a, b in strings)
            for k, (pat, rep) in enumerate(OPS):
                m2 = next((m for m in re.finditer(pat, code) if not in_str(m.start())), None)
                if not m2:
                    continue
                new = code[:m2.start()] + (str(int(m2.group(1)) + 1) if rep is None else rep) + code[m2.end():]
                if new != code:
                    cands.append((k, i, cur, new))
            # statement deletion: replace a simple statement (assignment or call) with pass
            st = code.strip()
            if (re.match(r"^[\w.\[\]'\"]+\s*(=|\+=|-=)\s*\S", st) or re.match(r"^[\w.]+\(.*\)$", st)) \
                    and not st.endswith((":", "(", "[", "{", ",", "\\")):
                indent = code[:len(code) - len(code.lstrip())]
                cands.append((len(OPS), i, cur, indent + "pass\n"))
    out, used_lines = [], set()
    for k, i, f, new in sorted(cands):  # operator order first, then position: varied, deterministic
        if i in used_lines:
            continue
        used_lines.add(i)
        mut = lines[:i] + ["+" + new] + lines[i + 1:]
        out.append({"file": f, "line_index": i, "op": OPS[k][0] if k < len(OPS) else "delete-statement", "patch": "".join(mut)})
        if len(out) >= MAX_MUTANTS:
            break
    return out


def main(iid, out):
    out = pathlib.Path(out); out.mkdir(parents=True, exist_ok=True)
    if (out / "seeded.json").exists():
        return
    try:
        os.mkdir(out / ".claim")
    except FileExistsError:
        return
    split = out.parent.name
    src = pathlib.Path(str(out).replace("/seeded/", "/")) / "result.json"
    inst = next(json.loads(l) for l in open(RI.VERIFIED) if json.loads(l)["instance_id"] == iid)
    r = json.loads(src.read_text()) if src.exists() else None
    muts = mutants(inst["patch"])
    rec = {"instance_id": iid, "split": split, "n_mutants": len(muts), "mutants": [], "tests_per_arm": {}}
    if not r or not muts:
        (out / "seeded.json").write_text(json.dumps(rec)); os.rmdir(out / ".claim"); return
    tmp = out / "tmp"; tmp.mkdir(exist_ok=True)
    box = RI.Box(iid)
    try:
        box.start()
        arms = {}
        for a, ar in r["arms"].items():
            mod = ar.get("module_final")
            adm = [fn for fn in (ar.get("admitted") or []) if fn in RI.test_names(mod or "")]
            gold = ar.get("gold") or {}
            ok_on_gold = [fn for fn in adm if (gold.get(fn, {}).get("gold") or [{}])[0].get("status") == "pass"]
            if mod and ok_on_gold:
                arms[a] = (mod, ok_on_gold)
            rec["tests_per_arm"][a] = len(ok_on_gold)
        for k, mu in enumerate(muts):
            entry = {"op": mu["op"], "file": mu["file"], "compiles": False, "caught": {}}
            ok = box.checkout(f"m{k}", mu["patch"], tmp)
            if ok:
                rc, _, _ = box.sh(f"python -m py_compile {mu['file']}")
                entry["compiles"] = rc == 0
            if entry["compiles"]:
                for a, (mod, tests) in arms.items():
                    path = f"/selwork/{a}_seed.py"; box.put_text(mod, path, tmp)
                    caught = [fn for fn in tests if box.run_fn(path, fn)["status"] != "pass"]
                    entry["caught"][a] = caught
            rec["mutants"].append(entry)
        (out / "seeded.json").write_text(json.dumps(rec))
        print(iid, split, [(m["compiles"], {a: len(c) for a, c in m["caught"].items()}) for m in rec["mutants"]], flush=True)
    finally:
        box.stop()
        if not (out / "seeded.json").exists():
            os.rmdir(out / ".claim")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
