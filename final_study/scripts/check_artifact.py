"""Check that the released code works from the records alone.

Run from final_study/ after unpacking records.tar.zst:

    python scripts/check_artifact.py

It (1) byte-compiles every Python file, (2) imports the pipeline modules without making model calls or starting
containers, (3) reruns every analysis script that reads only the records and compares each regenerated result file
with the committed one, (4) replays the worked example with scripts/demo_issue.py, and (5) redraws the report figures
into a temporary folder if matplotlib is installed. The committed result files are restored afterwards, so the check
leaves the tree unchanged. It exits with status 1 if any step fails.
"""
import json, os, py_compile, shutil, subprocess, sys, tempfile, pathlib, importlib

HERE = pathlib.Path(__file__).resolve().parents[1]
RESULTS = HERE / "results"
PY = sys.executable

# Analysis scripts that read only the records, in dependency order, with the result files each one writes.
ANALYSES = [
    (["analyze.py"], ["selection_results.json"]),
    (["scripts/a0_oracle_headroom.py"], ["a0_headroom.json"]),
    (["scripts/a1_static_baselines.py"], ["a1_static_baselines.json"]),
    (["scripts/review_stats.py"], ["review_stats.json"]),
    (["scripts/failure_analysis.py"], ["failure_analysis.json"]),
    (["scripts/repeats_budget.py"], ["repeats_budget.json"]),
    (["scripts/hybrid_selectors.py"], ["hybrid_selectors.json"]),
    (["scripts/pool5.py"], ["pool5.json"]),
    (["scripts/pool5_gen_analysis.py"], ["pool5_gen.json"]),
    (["scripts/pooled.py"], ["pooled.json"]),
    (["scripts/pooled_sonnet.py"], ["pooled_sonnet.json"]),
    (["scripts/cov_seeded.py"], ["cov_seeded.json"]),
    (["scripts/cov_seeded.py", "ARM=BND"], ["bnd_seeded.json"]),
    (["scripts/cov_seeded.py", "ARM=PALL"], ["pall_seeded.json"]),
    (["scripts/pall_extra.py"], ["pall.json"]),
    (["scripts/brief_metrics.py"], ["brief_metrics.json"]),
    (["scripts/exvote_analysis.py"], ["exvote.json"]),
    (["scripts/validity.py"], ["validity.json"]),
    (["scripts/curated_cases.py"], ["curated_cases.json", "curated_cases.tex"]),
]
# container_runner.py is not imported: it runs inside the SWE-bench container and starts with chdir("/testbed").
PIPELINE_MODULES = ["paths", "prompts", "run_issue", "analyze"]

failures = []


def report(ok, name, detail=""):
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))
    if not ok:
        failures.append(name)


def same(a, b):
    if a.suffix == ".json":
        try:
            return json.loads(a.read_text()) == json.loads(b.read_text())
        except ValueError:
            pass
    return a.read_bytes() == b.read_bytes()


def run(cmd, env=None, timeout=1800):
    return subprocess.run(cmd, cwd=HERE, env=env, capture_output=True, text=True, timeout=timeout)


# 0. Records present?
if not (HERE / "records").is_dir() and not os.environ.get("SEL_RUNS"):
    print("records/ not found. Unpack records.tar.zst in final_study/ first (see the repository README.md).")
    sys.exit(1)

# 1. Every Python file compiles.
bad = []
for f in sorted(HERE.rglob("*.py")):
    if any(p in f.parts for p in (".venv", "records", "__pycache__")):
        continue
    try:
        py_compile.compile(str(f), doraise=True)
    except py_compile.PyCompileError as e:
        bad.append(f"{f.relative_to(HERE)}: {e.msg.strip().splitlines()[-1]}")
report(not bad, "all Python files compile", "; ".join(bad))

# 2. Pipeline modules import without side effects (no model calls, no containers).
sys.path.insert(0, str(HERE))
for m in PIPELINE_MODULES:
    try:
        importlib.import_module(m)
        report(True, f"import {m}")
    except SystemExit as e:
        report(False, f"import {m}", f"exited with {e.code}")
    except Exception as e:
        report(False, f"import {m}", f"{type(e).__name__}: {e}")

# 3. Rerun the analyses and compare with the committed results.
backup = pathlib.Path(tempfile.mkdtemp(prefix="committed_results_"))
shutil.copytree(RESULTS, backup / "results")
try:
    for args, outs in ANALYSES:
        env = dict(os.environ)
        script = [a for a in args if "=" not in a]
        for a in args:
            if "=" in a:
                k, v = a.split("=", 1)
                env[k] = v
        name = " ".join(args)
        p = run([PY] + script, env=env)
        if p.returncode != 0:
            report(False, name, "error: " + (p.stderr.strip().splitlines() or ["no output"])[-1])
            continue
        diff = [o for o in outs if not (RESULTS / o).exists() or not same(RESULTS / o, backup / "results" / o)]
        report(not diff, name, "differs from committed: " + ", ".join(diff) if diff else "matches committed results")
finally:
    shutil.rmtree(RESULTS)
    shutil.copytree(backup / "results", RESULTS)
    shutil.rmtree(backup)

# 4. Replay the worked example.
p = run([PY, "scripts/demo_issue.py"])
ok = p.returncode == 0 and "django__django-11333" in p.stdout
report(ok, "scripts/demo_issue.py (worked example)", "" if ok else (p.stderr.strip().splitlines() or ["no output"])[-1])

# 5. Redraw the figures, if matplotlib is installed.
try:
    import matplotlib  # noqa: F401
    out = pathlib.Path(tempfile.mkdtemp(prefix="figs_"))
    p = run([PY, "scripts/figures.py", str(out)])
    made = sorted(x.name for x in out.glob("fig_*"))
    report(p.returncode == 0 and bool(made), "scripts/figures.py", f"{len(made)} files" if made else
           (p.stderr.strip().splitlines() or ["no figures"])[-1])
    shutil.rmtree(out)
except ImportError:
    print("[SKIP] scripts/figures.py (matplotlib not installed; pip install -r requirements.txt)")

print()
print("All checks passed." if not failures else f"{len(failures)} check(s) failed: " + ", ".join(failures))
sys.exit(1 if failures else 0)
