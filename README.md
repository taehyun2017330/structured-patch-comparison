# Tests That Break Plausible Patches

Final project for CMSC 848N (Fall 2026), **research track**, by Tanushree Banerjee, Taehyun Yang and Archit
Kambhamettu. The report is [`final_report/main.pdf`](final_report/main.pdf), and the code is in
[`final_study/`](final_study/).

When two LLM repair agents write different patches for the same GitHub issue and both pass the existing tests, we
generate tests that tell the patches apart and choose the one that fails fewer tests. We compare three ways of writing
those tests on SWE-bench Verified, using real candidate pairs from several repair systems, a pre-registered held-out
set (60 issues), the same model budget for every method and baselines without a model.

Commands below run from `final_study/`, and file paths are relative to it unless they start with `final_report/` or
`final_study/`.

## Submission contents (research track)

The table maps each item the course asks for to where it is in this repository.

| Required item | Where |
|---|---|
| Report | [`final_report/main.pdf`](final_report/main.pdf), with its LaTeX source in [`final_report/`](final_report/) |
| Runnable code | `run_issue.py`, `prompts.py` and `container_runner.py` (the pipeline), `analyze.py` and `scripts/` (every analysis and figure) |
| Dependencies and environment setup | "Environment and dependencies" below: Python 3.11, matplotlib ([`requirements.txt`](final_study/requirements.txt)), Jupyter for the demo and `zstd` for the records. New model runs also need rootless podman and the `claude` CLI |
| Configurations | "Run settings" below lists every setting and where it is set. The issue sets are in `data/*_ids.txt` and `data/cases*.jsonl`, the prompts in `prompts.py`, the GPU jobs in `slurm/*.sbatch`, and the frozen protocol in [`PREREGISTRATION.md`](final_study/PREREGISTRATION.md) |
| Setup commands | "Quick start" below |
| Evaluation commands | `python scripts/check_artifact.py` checks that the code reproduces the result files in the repository. "Reproduce every number in the report" gives one command per table, figure and analysis |
| Supporting evidence | Every prompt, response, token count, review and test result: `records.tar.zst` in the [`final-study-records-final`](https://github.com/taehyun2017330/structured-patch-comparison/releases/tag/final-study-records-final) release. The derived results are in `results/`, and a recorded live run is in `live_example/` |
| Demo | [`demo.ipynb`](final_study/demo.ipynb), with outputs, and `python scripts/demo_issue.py` |

## Environment and dependencies

| Needed for | What | Version we used |
|---|---|---|
| Everything | Python | 3.11 (3.11.18). The pipeline and analysis scripts use only the standard library |
| Figures | matplotlib, pinned in [`final_study/requirements.txt`](final_study/requirements.txt) | 3.11.2 |
| Demo notebook | Jupyter `notebook` (installs `ipykernel` and `nbconvert`) | 7.6.6 |
| Unpacking the records | `zstd`, for `tar -I zstd` (`apt install zstd` or `brew install zstd`) | any |
| New model runs only | Linux with rootless podman, and the `claude` CLI on a claude.ai subscription or an OpenAI-compatible server such as vLLM | see "Run new experiments" |

Reproducing the report needs only the first four rows: no GPU, container or model. The Quick start below sets up a
Python 3.11 venv and installs these. We tested it on a fresh copy of the repository (Linux, Python 3.11.18).

## Quick start

Everything in the report can be reproduced from the recorded runs, with no model, container or GPU. Python 3.11 is
needed. From the repository root:

```bash
cd final_study
curl -LO https://github.com/taehyun2017330/structured-patch-comparison/releases/download/final-study-records-final/records.tar.zst
tar -I zstd -xf records.tar.zst                  # unpacks records/ (27 MB). Skip the curl in the submission zip.
python3.11 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt notebook         # matplotlib for the figures, notebook for the demo

python scripts/check_artifact.py                 # 1. check that the code works (about 3 minutes)
jupyter notebook demo.ipynb                      # 2. demo: main results, worked example, replay any issue
python scripts/demo_issue.py                     # or replay the worked example in the terminal
```

1. **Check.** `scripts/check_artifact.py` compiles every Python file, imports the pipeline modules, reruns every
   analysis script that reads only the records and compares each regenerated result file with the one in the repository, replays
   the worked example and redraws the figures. It restores the original result files afterwards and ends with
   `All checks passed.` or the list of failed steps.
2. **Demo.** `demo.ipynb` recomputes Figure 3 and Table 2 from the per-issue records, plots the selection accuracy,
   replays the worked example (Figure 5) and any other issue, draws the failure-cause figure (Figure 4) and runs the check.
   It runs top to bottom in about a minute. The copy in the repository shows its outputs, so it can also be read on GitHub.
3. **Every number.** The table under "Reproduce every number in the report" gives one command per table, figure and
   analysis.
4. **One issue live (optional).** Section 7 of the notebook reruns the whole pipeline on one issue with new model
   calls, when `RUN_LIVE = True`. It needs Linux with rootless podman and the `claude` CLI logged in with a claude.ai
   subscription (`claude auth login`). It never uses an API key: `run_issue.py` refuses to start without a subscription
   login. One issue takes 2 to 5 minutes and about 80k tokens, plus a 3 GB image download the first time. The terminal
   equivalent is `python run_issue.py django__django-11333 runs_live/live/django__django-11333`.
5. **New runs from scratch.** "Run new experiments" below covers what new model calls need: rootless podman with the
   SWE-bench images, and the `claude` CLI or an OpenAI-compatible model server.

## Files

| Step | Script | Output |
|---|---|---|
| How often is exactly one candidate correct? | `scripts/a0_oracle_headroom.py` | `results/a0_headroom.json` |
| Build pairs + splits (Agentless-1.5 vs OpenHands-2.1, both Claude-3.5-Sonnet) | `scripts/build_cases.py` | `data/cases.jsonl` (gitignored), `results/cases_stats.json` |
| No-LLM baselines on all eligible pairs (B0, SIM) | `scripts/a1_static_baselines.py` | `results/a1_static_baselines.json` |
| Per-issue pipeline (B1/B2/P + blind review + container execution + voters) | `run_issue.py`, `prompts.py`, `container_runner.py` | `runs/<split>/<id>/` (outside repo) |
| Batch driver | `run_batch.py <split> <workers>` | `results/progress.json` |
| Selection + metrics | `analyze.py` | `results/selection_results.json` |
| Live progress page | `scripts/build_dashboard.py` | `dashboard.html` |

Data sources (public): SWE-bench Verified (HF `princeton-nlp/SWE-bench_Verified`),
SWE-bench/experiments `results.json`, per-patch `patch.diff`/`report.json` from the public
`swe-bench-submissions` S3 bucket, official `swebench/sweb.eval.x86_64.*` images (rootless podman).
Model: Claude Sonnet 5.5 via the `claude` CLI (no tools, custom system prompt). Correctness labels
are the official per-patch SWE-bench reports and are never shown to generators or the reviewer.
Environment: see "Environment and dependencies" above.

## Run settings

These are the settings for every run in the report. Each can be changed with the environment variable shown.

| Setting | Value | Where |
|---|---|---|
| Main model | Claude Sonnet 5.5 (`claude-sonnet-5-5`) through the `claude` CLI on a subscription login, no tools | `SEL_MODEL`, `run_issue.py` |
| Open-weights models | Qwen3-Coder-30B-A3B-Instruct-FP8, Devstral-Small-2507, gpt-oss-120b, served with vLLM on H100s, temperature 0.2, 64k context | `slurm/model_server.sbatch` |
| Token cap per method per issue | 60,000 (20k and 35k in the budget sweep) | `SEL_TOKEN_CAP` |
| Tests per method | at most 3, one repair round after running them | `MAX_TESTS`, `run_issue.py` |
| Test runs | each kept test runs twice on each candidate in a fresh process, 60 s timeout | `REPEATS`, `FN_TIMEOUT` |
| Code context | up to 48,000 characters of the original code around every changed hunk | `CTX_CHARS` |
| Methods | `B1`, `B2`, `P`, and the extra methods `COV`, `BND`, `PALL` | `SEL_ARMS`, `prompts.py` |
| Execution | official `swebench/sweb.eval.x86_64.*` images in rootless podman | `container_runner.py` |
| Splits | pilot 24, held-out 60 (`data/heldout_ids.txt`), extension and two more pairs | `data/`, `PREREGISTRATION.md` |

## Reproduce every number in the report

Set up as in the Quick start above, then run any command in the table below from `final_study/`.

### Demo: replay one issue

```bash
python scripts/demo_issue.py                         # heldout django__django-11333, the worked example (Figure 5 of the report)
python scripts/demo_issue.py heldout <instance_id>   # any other recorded issue
```

It prints the two candidates and their hidden-test labels, then for the issue-only (B1), both-patch (B2) and justified (P) tests each test, whether the reviewer kept
it (with the reason when it was dropped), its result on both candidates, the choice, and whether the choice was right. It
reads only the records, so it needs no model, container or network.

`records.tar.zst` (a release asset, not in the git tree) holds every per-issue record, including the COV, BND and PALL runs and the seeded-fault runs (`result.json`, `llm_calls.jsonl` with each prompt, response and token
count, `seeded.json`, `exvote.json`), the case files and the SWE-bench results the headroom analysis reads.
`paths.py` finds them in `records/` automatically. To use another location, set `SEL_RUNS` and `SEL_EXPERIMENTS`.
`python scripts/check_artifact.py` checks that every analysis script runs and that the regenerated results match the ones in the repository.
Two parts need more than the records: new runs need the SWE-bench images and a model, and
`scripts/contamination_probe.py` and `scripts/image_equivalence.py` make model calls or run containers.

All commands run from `final_study/`, in the environment from the Quick start. Runs (model calls) are separate from analysis; the analysis
scripts read only the recorded runs.

| Report item | Command | Output |
|---|---|---|
| Fig. 3 (how often the choice matters) | `python scripts/a0_oracle_headroom.py` | `results/a0_headroom.json` |
| Model-free baselines (B0, SIM) | `python scripts/a1_static_baselines.py` | `results/a1_static_baselines.json` |
| Table 2, held-out CIs, Table 3 (what the tests did) | `python analyze.py` | `results/selection_results.json` |
| Paired-difference CIs, RQ1, no-review, compute | `python scripts/review_stats.py` | `results/review_stats.json` |
| Table 5 (Qwen pairs), Fig. 6 (models) | `python analyze.py` | same |
| Fig. 4 (failure causes), cost per correct choice | `python scripts/failure_analysis.py` | `results/failure_analysis.json` |
| Run-to-run variation, token budget | `python scripts/repeats_budget.py` | `results/repeats_budget.json` |
| Voting on ties | `python scripts/hybrid_selectors.py` | `results/hybrid_selectors.json` |
| Five-candidate pools (reused tests) | `python scripts/pool5.py` | `results/pool5.json` |
| P − B2 pooled over all models | `python scripts/pooled.py` | `results/pooled.json` |
| Main result on all 316 Sonnet test issues (Table 2 last column) | `python scripts/pooled_sonnet.py` | `results/pooled_sonnet.json` |
| Coverage-driven method (COV) and seeded faults | `python scripts/cov_seeded.py` | `results/cov_seeded.json` |
| Boundary-value method (BND) | `ARM=BND python scripts/cov_seeded.py` | `results/bnd_seeded.json` |
| P without its skip rule (PALL), plan in `data/pall_plan.md` | `python scripts/pall_extra.py` | `results/pall.json` |
| Curated cases (Table 4) | `python scripts/curated_cases.py` | `results/curated_cases.tex` |
| Replay one issue (demo) | `python scripts/demo_issue.py` | printed |
| Demo notebook | `jupyter notebook demo.ipynb` | in the notebook |
| Check the whole artifact | `python scripts/check_artifact.py` | printed |
| Contamination probe (model calls) | `python scripts/contamination_probe.py` | `results/contamination_probe.json` |
| Image equivalence (containers) | `python scripts/image_equivalence.py` | `results/image_equivalence.json` |
| All figures | `python scripts/figures.py <out_dir>` | `fig_*.pdf` |

## Run new experiments (model calls and containers)

Reproducing the report needs only the records. New runs need more:

1. **Linux with rootless podman**, about 10 GB of free disk per parallel issue for the SWE-bench images, which are
   pulled on first use (`swebench/sweb.eval.x86_64.<instance>`). Set `SEL_PODROOT` to a writable folder for podman's storage.
2. **Python 3.11** with `pip install -r requirements.txt`. The pipeline itself uses only the standard library.
3. **A model.** For Claude, install the `claude` CLI and run `claude auth login` with a claude.ai subscription.
   `run_issue.py` refuses to start if the login is an API key, so it never spends money by accident. For an open model,
   start an OpenAI-compatible server (for example `vllm serve Qwen/Qwen3-Coder-30B-A3B-Instruct-FP8 --max-model-len 65536`),
   write its base URL to a file, and set `SEL_BACKEND=openai SEL_MODEL=<served name> SEL_OPENAI_BASE_FILE=<that file>`.
4. **The candidate pairs.** `data/cases.jsonl` comes in the records archive. `python scripts/build_cases.py` rebuilds it from
   the SWE-bench Verified dataset and the public submissions' patches, which are also in the archive.

Then run one issue, or a whole split:

```bash
python run_issue.py django__django-11333 runs/try/django__django-11333   # one issue, writes result.json and llm_calls.jsonl
python run_batch.py heldout 4                                          # the 60 held-out issues, 4 at a time
SEL_ARMS=BND python run_issue.py <instance_id> runs/try_bnd/<instance_id>  # only one extra method
python analyze.py                                                      # then the scripts above
```

A Sonnet issue takes about two minutes for the three methods. On a Slurm cluster, `slurm/issue_worker2.sbatch` runs a task
list (`outdir|cases|instance_id` per line, set `TASKS`, `K`, `N`, `PAR`) and `slurm/model_server.sbatch` starts a vLLM
server. Both contain our cluster's paths, which you need to change. The pre-registration is `PREREGISTRATION.md`,
written before the held-out runs.

## Rest of the repository

The folders outside `final_study/` and `final_report/` hold an earlier pipeline that ran on one curated SymPy case.
[`SYMPY_CASE.md`](SYMPY_CASE.md) describes it. The final study does not use it.
