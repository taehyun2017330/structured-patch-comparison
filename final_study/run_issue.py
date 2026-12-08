"""Per-issue pipeline for the final study.

Arms: B1 (issue-only generation), B2 (candidate-aware generation), P (structured
difference -> justified-expectation -> tests). Each LLM arm: <=2 generation calls
(initial + one revision with execution feedback) + 1 blind review call, and a hard
token cap per arm (TOKEN_CAP, counted from CLI usage receipts). Execution happens in the
official SWE-bench image for the instance (rootless podman, --network none).

Non-LLM arms computed later from the recorded executions (see analyze.py):
B0 fixed order, SIM patch-consensus, VOTE behavioral consensus over 3 other systems' patches.

Usage: python run_issue.py <instance_id> <out_dir>
"""
import concurrent.futures as cf, hashlib, json, os, pathlib, re, subprocess, sys, time, uuid, getpass

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import prompts as PR  # noqa

MODEL = os.environ.get("SEL_MODEL", "claude-sonnet-5-5")
TOKEN_CAP = int(os.environ.get("SEL_TOKEN_CAP", "60000"))
MAX_TESTS = 3
POOL5 = os.environ.get("SEL_POOL5") == "1"
ARMS_ENV = [a for a in os.environ.get("SEL_ARMS", "").split(",") if a]  # e.g. "COV" to run only the coverage arm


def changed_new_lines(patch):
    """{file: [line numbers in the patched file that the patch adds or changes]} for non-test .py files."""
    out, cur, ln = {}, None, 0
    for line in patch.splitlines():
        m = re.match(r"^\+\+\+ b/(\S+)", line)
        if m:
            f = m.group(1)
            # library code only: skip tests and throwaway top-level scripts such as reproduce.py
            cur = f if f.endswith(".py") and "/" in f and not re.search(r"(^|/)tests?/|test_[^/]*\.py$", f) else None
            continue
        m = re.match(r"^@@ -\d+(?:,\d+)? \+(\d+)", line)
        if m:
            ln = int(m.group(1)); continue
        if cur is None or line.startswith(("---", "diff ", "index ")):
            continue
        if line.startswith("+"):
            if line[1:].strip() and not line[1:].strip().startswith("#"):
                out.setdefault(cur, []).append(ln)
            ln += 1
        elif line.startswith(" "):
            ln += 1
    return out  # exploratory: generators see and tests run on all five candidates
REPEATS = 2
FN_TIMEOUT = 60
_TMP = f"/tmp/{getpass.getuser()}"  # podman storage defaults to a per-user folder; override with SEL_PODROOT/SEL_PODRUN
PODMAN = ["podman", "--root", os.environ.get("SEL_PODROOT", f"{_TMP}/podroot"),
          "--runroot", os.environ.get("SEL_PODRUN", f"{_TMP}/podrun"),
          "--storage-opt", "overlay.ignore_chown_errors=true"]  # images with UIDs outside subuid range
if os.environ.get("SEL_CGROUPFS"):  # compute nodes without a systemd user session
    PODMAN += ["--cgroup-manager=cgroupfs"]
CTX_CHARS = 48000
CASES = pathlib.Path(os.environ.get("SEL_CASES", HERE / "data" / "cases.jsonl"))
VERIFIED = HERE / "data" / "swebench_verified.jsonl"


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


# ---------------------------------------------------------------- LLM (Pro subscription via claude CLI)
class RateLimited(Exception):
    pass


# Never pay per call: strip every API-key / alternate-provider variable so the CLI can only use the
# user's claude.ai subscription login, and refuse to run if the login is anything else.
SUBSCRIPTION_ENV = {k: v for k, v in os.environ.items()
                    if not (k.startswith("ANTHROPIC_") or k in ("CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX",
                                                                "AWS_BEARER_TOKEN_BEDROCK"))}


def assert_subscription():
    if os.environ.get("SEL_BACKEND") == "openai":
        return  # local open-weights server, no Anthropic calls
    out = subprocess.run(["claude", "auth", "status"], capture_output=True, text=True, env=SUBSCRIPTION_ENV).stdout
    st = json.loads(out)
    if not (st.get("loggedIn") and st.get("authMethod") == "claude.ai" and st.get("apiProvider") == "firstParty"):
        raise SystemExit(f"refusing to run: claude CLI is not on the claude.ai subscription login ({st})")


def llm(prompt, acct, label, outdir):
    """One headless call, no tools, custom system prompt. Records full receipt."""
    est = len(prompt) // 3 + 8000
    if acct["tokens"] + est > TOKEN_CAP:
        acct["skipped"].append(label)
        return None
    if os.environ.get("SEL_BACKEND") == "openai":
        return llm_openai(prompt, acct, label, outdir)
    cmd = ["claude", "-p", "--model", MODEL, "--system-prompt", PR.SYSTEM, "--tools", "",
           "--setting-sources", "", "--strict-mcp-config", "--no-session-persistence",
           "--output-format", "json"]
    for attempt in range(6):
        p = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=900, cwd="/tmp",
                           env=SUBSCRIPTION_ENV)
        try:
            d = json.loads(p.stdout)
        except Exception:
            d = {"is_error": True, "result": p.stdout[-2000:] + p.stderr[-2000:]}
        txt = str(d.get("result", ""))
        if d.get("is_error") and re.search(r"limit|rate|overloaded|529|429", txt, re.I):
            wait = 600 * (attempt + 1)
            log("rate/usage limit hit; sleeping", wait, txt[:200])
            time.sleep(wait)
            continue
        break
    else:
        raise RateLimited(label)
    u = d.get("usage", {}) or {}
    toks = sum(int(u.get(k, 0) or 0) for k in
               ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
    acct["tokens"] += toks
    acct["calls"] += 1
    acct["list_usd"] += float(d.get("total_cost_usd", 0) or 0)
    rec = {"label": label, "prompt": prompt, "response": d.get("result"), "usage": u, "tokens": toks,
           "is_error": d.get("is_error", False), "model": MODEL}
    with open(outdir / "llm_calls.jsonl", "a") as f:
        f.write(json.dumps(rec) + "\n")
    return None if d.get("is_error") else d.get("result", "")


def llm_openai(prompt, acct, label, outdir):
    """Same budget accounting, via a local vLLM OpenAI-compatible server (open-weights generator)."""
    import urllib.request
    import random, glob
    body = {"model": MODEL, "temperature": 0.2, "max_tokens": 8000,
            "messages": [{"role": "system", "content": PR.SYSTEM}, {"role": "user", "content": prompt}]}
    d, err = None, None
    for attempt in range(8):
        # any live vLLM replica (one URL file per Slurm job) or the original single server
        url_dir = os.environ.get("SEL_VLLM_URL_DIR")  # optional folder of <model>/*.url files written by slurm/model_server.sbatch
        urls = [open(f).read().strip() for f in glob.glob(f"{url_dir}/{MODEL}/*.url")] if url_dir else []
        if os.environ.get("SEL_OPENAI_BASE_FILE") and os.path.exists(os.environ["SEL_OPENAI_BASE_FILE"]):
            urls.append(open(os.environ["SEL_OPENAI_BASE_FILE"]).read().strip())
        base = random.choice(urls or [os.environ.get("SEL_OPENAI_BASE", "")])
        try:
            req = urllib.request.Request(base.rstrip("/") + "/v1/chat/completions", data=json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json"})
            d = json.loads(urllib.request.urlopen(req, timeout=900).read())
            break
        except Exception as e:  # server busy / restarting
            err = repr(e)
            time.sleep(30 * (attempt + 1))
    text = d["choices"][0]["message"]["content"] if d else None
    u = (d or {}).get("usage", {}) or {}
    toks = int(u.get("total_tokens", 0) or 0)
    acct["tokens"] += toks
    acct["calls"] += 1
    with open(outdir / "llm_calls.jsonl", "a") as f:
        f.write(json.dumps({"label": label, "prompt": prompt, "response": text, "usage": u, "tokens": toks,
                            "is_error": d is None, "error": err, "model": MODEL}) + "\n")
    return text


def extract(text, lang):
    if not text:
        return None
    m = re.findall(r"```" + lang + r"\s*\n(.*?)```", text, re.S)
    return m[-1] if m else None


def test_names(module):
    return re.findall(r"^def (test_\w+)\s*\(", module or "", re.M)[:MAX_TESTS]


# ---------------------------------------------------------------- container
class Box:
    def __init__(self, iid):
        # User-approved: Epoch AI's GHCR rebuild of the official SWE-bench environments first (Docker Hub
        # anonymous pull limit hit), official Docker Hub image as fallback. Same /testbed and `testbed` env.
        self.images = ["ghcr.io/epoch-research/swe-bench.eval.x86_64." + iid + ":latest",
                       "docker.io/swebench/sweb.eval.x86_64." + iid.replace("__", "_1776_").lower() + ":latest"]
        self.image = self.images[0]
        self.name = "sel_" + uuid.uuid4().hex[:10]
        self.cur = None

    def sh(self, cmd, timeout=600):
        full = PODMAN + ["exec", self.name, "bash", "-lc",
                         "source /opt/miniconda3/bin/activate testbed >/dev/null 2>&1; cd /testbed; " + cmd]
        try:
            p = subprocess.run(full, capture_output=True, text=True, timeout=timeout)
            return p.returncode, p.stdout, p.stderr
        except subprocess.TimeoutExpired:
            return 124, "", "timeout"

    def start(self):
        for k in range(6):  # try each registry; back off if both fail
            ok = False
            for im in self.images:
                if subprocess.run(PODMAN + ["pull", "-q", im], capture_output=True, timeout=1800).returncode == 0:
                    self.image, ok = im, True
                    break
            if ok:
                break
            time.sleep(60 * (k + 1))
        subprocess.run(PODMAN + ["run", "-d", "--network", "none", "--name", self.name, self.image,
                                 "sleep", "infinity"], check=True, capture_output=True)
        self.sh("mkdir -p /selwork && git status --porcelain | head -3")
        self.put(HERE / "container_runner.py", "/selwork/runner.py")

    def put(self, src, dst):
        subprocess.run(PODMAN + ["cp", str(src), f"{self.name}:{dst}"], check=True, capture_output=True)

    def put_text(self, text, dst, tmpdir):
        f = pathlib.Path(tmpdir) / ("x_" + uuid.uuid4().hex[:8])
        f.write_text(text)
        self.put(f, dst)
        f.unlink()

    def checkout(self, version, patch, tmpdir):
        if self.cur == version:
            return True
        self.sh("git checkout -q -- . && git clean -fdq")
        if patch:
            self.put_text(patch, "/selwork/v.patch", tmpdir)
            rc, o, e = self.sh("git apply -v /selwork/v.patch || patch --batch --fuzz=5 -p1 -i /selwork/v.patch")
            if rc != 0:
                self.cur = None
                return False
        self.cur = version
        return True

    def run_fn(self, module_path, fn, cov_path=None):
        env = f"SELCOV={cov_path} " if cov_path else ""
        rc, o, e = self.sh(f"{env}timeout {FN_TIMEOUT} python /selwork/runner.py {module_path} {fn}",
                           timeout=FN_TIMEOUT + 60)
        m = re.search(r"^SELRESULT=(.*)$", o, re.M)
        if m:
            return json.loads(m.group(1))
        return {"status": "timeout" if rc in (124, 137) else "crash", "exc_type": None,
                "msg": (o[-200:] + e[-300:])}

    def stop(self):
        subprocess.run(PODMAN + ["rm", "-f", self.name], capture_output=True)
        # free /tmp: each instance image is used by exactly one issue
        # no -f: a forced rmi also kills other containers using the same image (same issue run by another
        # experiment on this node); a plain rmi just fails while the image is in use
        subprocess.run(PODMAN + ["rmi", self.image], capture_output=True)


def file_windows(box, patches):
    """Original-code excerpts around every hunk touched by any candidate (non-test files)."""
    spans = {}
    for p in patches:
        cur = None
        for line in p.splitlines():
            m = re.match(r"^diff --git a/(\S+)", line)
            if m:
                cur = m.group(1)
                if re.search(r"(^|/)tests?/|test_[^/]*\.py$", cur) or not cur.endswith(".py"):
                    cur = None
                continue
            m = re.match(r"^@@ -(\d+)(?:,(\d+))?", line)
            if m and cur:
                a, n = int(m.group(1)), int(m.group(2) or 1)
                spans.setdefault(cur, []).append((max(1, a - 50), a + n + 50))
    out, total = [], 0
    for f, ss in spans.items():
        rc, txt, _ = box.sh(f"cat -n {f} 2>/dev/null")
        lines = txt.splitlines()
        ss.sort()
        merged = []
        for a, b in ss:
            if merged and a <= merged[-1][1] + 5:
                merged[-1] = (merged[-1][0], max(b, merged[-1][1]))
            else:
                merged.append((a, b))
        # module header (imports) + windows
        chunk = [f"### {f}", "```python"] + lines[:30] + ["..."]
        for a, b in merged:
            chunk += lines[a - 1:b] + ["..."]
        chunk.append("```")
        s = "\n".join(chunk)
        if total + len(s) > CTX_CHARS:
            s = s[:max(0, CTX_CHARS - total)] + "\n...(truncated)\n```"
        out.append(s)
        total += len(s)
        if total >= CTX_CHARS:
            break
    return "\n\n".join(out) if out else "(no Python source files touched)"


def strip_tests(patch):
    """Candidates shown to generators without any test-file hunks they may have added."""
    parts = re.split(r"(?=^diff --git )", patch, flags=re.M)
    keep = [p for p in parts if not re.search(r"^diff --git a/\S*(tests?/|test_)", p, re.M)]
    return "".join(keep)


def fmt_feedback(results, versions):
    lines = []
    for fn, per in results.items():
        bits = []
        for v in versions:
            r = per.get(v, {})
            s = r.get("status")
            extra = f" {r.get('exc_type')}: {r.get('msg','')[:160]}" if s != "pass" else ""
            bits.append(f"{v}={s}{extra}")
        lines.append(f"- {fn}: " + " | ".join(bits))
    return "\n".join(lines) or "(no test functions found)"


# ---------------------------------------------------------------- main
def main(iid, outdir):
    outdir = pathlib.Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    if (outdir / "result.json").exists():
        log(iid, "already done")
        return
    try:  # atomic claim so any number of workers can share one task list without running an issue twice
        os.mkdir(outdir / ".claim")
    except FileExistsError:
        log(iid, "claimed by another worker")
        return
    try:
        _main(iid, outdir)
    finally:
        if not (outdir / "result.json").exists():
            os.rmdir(outdir / ".claim")  # release so a retry pass can pick it up


def _main(iid, outdir):
    case = next(json.loads(l) for l in open(CASES) if json.loads(l)["instance_id"] == iid)
    inst = next(json.loads(l) for l in open(VERIFIED) if json.loads(l)["instance_id"] == iid)
    C = {c["id"]: c for c in case["candidates"]}
    voters = {f"V{k+1}": v for k, v in enumerate(case["voters"])}
    tmp = outdir / "tmp"
    tmp.mkdir(exist_ok=True)
    t0 = time.time()
    box = Box(iid)
    box.start()
    lock = __import__("threading").Lock()
    try:
        ctx = file_windows(box, [c["patch"] for c in C.values()])
        issue_block = PR.ISSUE_BLOCK.format(repo=inst["repo"], issue=inst["problem_statement"][:12000], context=ctx)
        cand_block = PR.CAND_BLOCK.format(c1=strip_tests(C["C1"]["patch"])[:15000],
                                          c2=strip_tests(C["C2"]["patch"])[:15000])
        rules = PR.RUN_RULES.format(max_tests=MAX_TESTS)
        versions = {"orig": None, "C1": C["C1"]["patch"], "C2": C["C2"]["patch"]}
        pool = ["C1", "C2"]
        if POOL5:  # voters become candidates C3..C5 (fixed order), shown to the generator
            for k, v in enumerate(case["voters"], 3):
                versions[f"C{k}"] = v["patch"]
            pool = [k for k in versions if k != "orig"]
            cand_block = PR.cand_block_n([strip_tests(versions[k])[:9000] for k in pool])
        apply_ok = {}

        def execute(arm, tag, module, vers, reps=1):
            path = f"/selwork/{arm}_{tag}.py"
            res = {}
            with lock:  # single container; serialize checkouts
                box.put_text(module, path, tmp)
                for v in vers:
                    patch = versions.get(v) if v in versions else voters[v]["patch"]
                    ok = box.checkout(v, patch, tmp)
                    apply_ok[v] = ok
                    for fn in test_names(module):
                        for r in range(reps):
                            out = box.run_fn(path, fn) if ok else {"status": "apply_error"}
                            res.setdefault(fn, {}).setdefault(v, []).append(out)
            return res

        def first(res):
            return {fn: {v: rs[0] for v, rs in per.items()} for fn, per in res.items()}

        def cov_feedback(arm, module):
            """Run round-1 tests on orig and both candidates; trace changed lines of each candidate."""
            path = f"/selwork/{arm}_r1.py"; res = {}; lines_txt = []
            with lock:
                box.put_text(module, path, tmp)
                for v in ["orig"] + pool:
                    patch = versions.get(v)
                    ok = box.checkout(v, patch, tmp)
                    targets = changed_new_lines(patch) if patch else {}
                    cpath = None
                    if targets:
                        cpath = f"/selwork/cov_{v}.json"; box.put_text(json.dumps(targets), cpath, tmp)
                    covered = {}
                    for fn in test_names(module):
                        out = box.run_fn(path, fn, cpath) if ok else {"status": "apply_error"}
                        res.setdefault(fn, {})[v] = out
                        for f, ls in (out.get("covered") or {}).items():
                            covered.setdefault(f, set()).update(ls)
                    if targets:
                        missing = {f: [l for l in ls if l not in covered.get(f, set())] for f, ls in targets.items()}
                        n_all = sum(len(ls) for ls in targets.values()); n_miss = sum(len(ls) for ls in missing.values())
                        txt = [f"Candidate {v[1:]}: your tests executed {n_all - n_miss} of {n_all} changed lines."]
                        for f, ls in missing.items():
                            if ls:
                                rc, src, _ = box.sh(f"cat -n {f} 2>/dev/null")
                                srcl = src.splitlines()
                                for l in ls[:12]:
                                    txt.append(f"  not executed: {f}:{l}: {srcl[l-1].split(chr(9),1)[-1].strip() if l-1 < len(srcl) else ''}")
                        lines_txt.append("\n".join(txt))
            return res, "\n".join(lines_txt) or "(no changed Python lines)"

        def arm_run(arm):
            acct = {"tokens": 0, "calls": 0, "list_usd": 0.0, "skipped": []}
            rec = {"arm": arm}
            base = issue_block + ("" if arm == "B1" else cand_block) + rules
            task = {"B1": PR.TASK_B1, "B2": PR.TASK_B2_N if POOL5 else PR.TASK_B2,
                    "P": PR.TASK_P_N if POOL5 else PR.TASK_P, "COV": PR.TASK_COV, "BND": PR.TASK_BND, "PALL": PR.TASK_PALL}[arm]
            r1 = llm(base + task, acct, f"{arm}.gen1", outdir)
            mod = extract(r1, "python")
            if arm in ("P", "PALL"):
                rec["analysis"] = extract(r1, "json")
            rec["module_r1"] = mod
            if mod and test_names(mod) and arm == "COV":
                fb, cov_txt = cov_feedback(arm, mod)
                rec["feedback_r1"] = fb
                rev = PR.REVISE_COV.format(feedback=fmt_feedback(fb, ["orig"] + pool), coverage=cov_txt)
                r2 = llm(base + task + "\n## Your round-1 module\n```python\n" + mod + "\n```\n" + rev,
                         acct, f"{arm}.gen2", outdir)
                if r2 and r2.strip() != "KEEP":
                    mod = extract(r2, "python") or mod
            elif mod and test_names(mod):
                fb_vers = ["orig"] if arm == "B1" else ["orig"] + pool
                fb = first(execute(arm, "r1", mod, fb_vers))
                rec["feedback_r1"] = fb
                rev = (PR.REVISE_B1 if arm == "B1" else (PR.REVISE_CAND_N if POOL5 else PR.REVISE_CAND)).format(
                    feedback=fmt_feedback(fb, fb_vers))
                r2 = llm(base + task + "\n## Your round-1 module\n```python\n" + mod + "\n```\n" + rev,
                         acct, f"{arm}.gen2", outdir)
                if r2 and r2.strip() != "KEEP":
                    mod = extract(r2, "python") or mod
            rec["module_final"] = mod
            if not mod or not test_names(mod):
                rec.update(acct=acct, admitted=[], final={})
                return rec
            rv = llm(PR.REVIEW.format(issue_block=issue_block, module=mod), acct, f"{arm}.review", outdir)
            try:
                dec = json.loads(extract(rv, "json"))["tests"]
                rec["review"] = dec
                rec["admitted"] = [d["name"] for d in dec if d.get("decision") == "ADMIT"]
            except Exception:
                rec["review"] = None
                rec["admitted"] = []  # no valid review => nothing admitted (pre-registered)
            rec["final"] = execute(arm, "final", mod, ["orig"] + pool, reps=REPEATS)
            if not POOL5:  # expectation-free behavioral signatures on the 3 voter patches (1 rep)
                rec["voters"] = execute(arm, "final", mod, list(voters), reps=1)
            rec["acct"] = acct
            return rec

        arm_names = ARMS_ENV or (["B2", "P"] if POOL5 else ["B1", "B2", "P"])  # B1 never sees candidates: reuse pair-mode B1
        with cf.ThreadPoolExecutor(3) as ex:
            arms = dict(zip(arm_names, ex.map(arm_run, arm_names)))
        # Evaluation only (after every arm has finished and its selection inputs are fixed): run each arm's
        # final tests once on the developer patch. A test failing there encodes an unjustified expectation.
        versions["gold"] = inst["patch"]
        for a, rec in arms.items():
            if rec.get("module_final") and test_names(rec["module_final"]):
                rec["gold"] = execute(a, "final", rec["module_final"], ["gold"], reps=1)
        result = {"instance_id": iid, "repo": inst["repo"], "split": case.get("split"),
                  "n_correct": case["n_correct"], "model": MODEL, "token_cap": TOKEN_CAP,
                  "labels": {k: c["resolved"] for k, c in C.items()},
                  "systems": {k: c["system"] for k, c in C.items()},
                  "voter_systems": {k: v["system"] for k, v in voters.items()},
                  "pool5": POOL5,
                  "apply_ok": apply_ok, "arms": arms, "seconds": round(time.time() - t0, 1), "image": box.image}
        (outdir / "result.json").write_text(json.dumps(result, indent=1))
        log(iid, "done", result["seconds"], "s")
    finally:
        box.stop()


if __name__ == "__main__":
    assert_subscription()
    main(sys.argv[1], sys.argv[2])
