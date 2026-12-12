# Structured patch comparison

> **Final project (CMSC 848N, Fall 2026, research track):** the final study, *Tests That Break Plausible Patches*, is in
> [`final_study/`](final_study/README.md). Its README starts with a table of where each required item is
> (code, dependencies, configurations, setup and evaluation commands, supporting evidence). It also has a quick start (setup, a check that the code works and a
> demo notebook, `final_study/demo.ipynb`), the run settings and one command per number in the report. The report source is in [`final_report/`](final_report/), and the per-issue records are the `records.tar.zst`
> asset of the [`final-study-records-final`](https://github.com/taehyun2017330/structured-patch-comparison/releases/tag/final-study-records-final)
> release. The rest of this README describes the original pipeline on one SymPy case.

Two fixes can pass the same tests and still behave differently. This pipeline checks whether comparing the fixes helps generate a test that distinguishes them. The repository includes a curated SymPy case where two fixes change how `sinc` is printed as C code.

## What’s implemented

1. Prepare two pinned patches and run the same visible tests twice on the original and both candidates.
2. Compare four conditions. **B0** uses existing tests, **B1** generates tests from the issue and original code, **B2** also sees both patches, and **P** maps patch differences to test scenarios before generating tests.
3. Review proposed assertions, run admitted tests in fresh sandboxed processes, and record the selection or fallback. Save the tests, execution receipts, and selection decisions for inspection.
4. Evaluate the locked selection against separate tests. The repository includes the evaluator code and the recorded evaluation summary.

In the recorded case, B1, B2, and P’s second attempt each produced a test that distinguished the two fixes. All three selected C01, the same candidate B0 recommended. P’s first attempt failed citation validation. The case demonstrates the workflow and leaves the benefit of structured comparison open.

## Run it

Verify the recorded evidence with Python 3.11 or newer. This checks file hashes and recomputes the recorded selections.

```sh
python3.11 tools/verify_recorded.py --artifact artifact/development-evidence.zip
```

To run B0 and replay the reviewed B1/B2/P tests, use macOS with Apple Command Line Tools, Python 3.11 or newer, and Python 3.9 for historical SymPy. These commands use the bundled source and patches and make zero model calls.

```sh
python3.9 -m venv .venv-runtime
.venv-runtime/bin/python -m pip install -r requirements-runtime.txt
python3.11 tools/run_comparison.py setup --python .venv-runtime/bin/python
python3.11 tools/run_comparison.py run --condition B0 --output runs/B0
python3.11 tools/run_comparison.py replay --condition all --output runs/replay
```

The baseline selection is in `runs/B0/selection.json`. Replay writes fresh results by condition under `runs/replay/`. For prerequisites, individual conditions, and optional fresh generation with a compatible Codex CLI and a frozen evaluation manifest, see the [full run guide](docs/RUNNING.md).

The [recorded evidence ZIP](artifact/development-evidence.zip) contains the five historical attempts and an independent evaluation summary. [Evidence provenance](artifact/recorded/projection.json) describes which records were included.
