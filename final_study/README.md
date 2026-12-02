# Final study: selecting between real agent patches

Addresses the midterm feedback: real multi-system candidate pools, stratified by how many
candidates pass the hidden tests, a pilot (24 issues) then a held-out set (60 issues),
lower and matched per-arm budget, a non-LLM baseline, and one pre-registered metric.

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
Environment: conda env `patchsel` (Python 3.11).
