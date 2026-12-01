# Run the artifact

Run every command below from the repository root. Use a new directory for each run. Setup writes to `work/curated` by default. To repeat setup, pass a fresh `--workspace` path to setup and the commands that use it.

## Environment

| Task | Required environment |
|---|---|
| Offline artifact verification | Python 3.11+, standard library only; no model credentials or candidate runtime |
| Actual B0 execution and B1/B2/P replay | macOS with `/usr/bin/sandbox-exec`; Apple Command Line Tools providing `git`, `xcrun`, Clang and a macOS SDK; Python 3.11+ for the runner; Python 3.9 with `mpmath==1.3.0` for historical SymPy |
| Fresh B1/B2/P generation | The execution environment above, plus an authenticated compatible Codex CLI and access to `gpt-6-astra` with `high` reasoning |

The original execution used target Python **3.9.23**, `mpmath` **1.3.0**, Apple Clang **15.0.0**, and the **MacOSX14.4 SDK**. Setup records the actual local compiler, SDK and helper hashes before execution. A different toolchain is a new replay environment, not a claim of bit-for-bit reproduction.

The production sandbox backend is macOS-specific. Linux and Windows can inspect and verify the recorded artifact; this distribution does not claim that they can execute the native pipeline. A missing sandbox or compiler is an environment failure, not a candidate rejection.

Check prerequisites:

```sh
python3.11 --version
python3.9 --version
test -x /usr/bin/sandbox-exec
xcrun --find clang
xcrun --show-sdk-path
git --version
```

If Apple Command Line Tools are absent, install them with `xcode-select --install` before continuing. Obtain the two Python versions through your usual environment manager. The host runner uses the standard library; only the historical target runtime needs the pinned dependency:

```sh
python3.9 -m venv .venv-runtime
.venv-runtime/bin/python -m pip install -r requirements-runtime.txt
```

## Files that control the run

The checked-in [`configs/`](../configs/) directory defines the curated case and bounded generation protocol. [`requirements-runtime.txt`](../requirements-runtime.txt) pins the historical runtime dependency. [`vendor/`](../vendor/) contains the pinned SymPy archive and two anonymous candidate patches. Setup resolves local paths and writes fresh runtime configuration under the ignored workspace; it does not depend on the original researcher's absolute filesystem paths.

The public C helper is documented in [`repair_comparison/support/README.txt`](../repair_comparison/support/README.txt). All generation conditions and their reviewers receive the same helper documentation. Candidate-aware B2 and structured P receive anonymous candidate code; B1 receives only the issue and original public context. Candidate outcomes and independent evaluation labels are excluded from generation packets.

## Offline verification

```sh
python3.11 tools/verify_recorded.py
python3.11 tools/verify_recorded.py --artifact artifact/development-evidence.zip
```

The first command checks the unpacked records; the second checks the downloadable ZIP. They verify file checksums, exact generated test source hashes, and selections recomputed from recorded review/execution evidence. They do **not** run the SymPy test suite, compile C, contact a model, or rerun independent evaluation.

A successful check reports `passed: true`, `run_count: 5`, `generated_test_versions: 3`, `worker_executions: 25`, and `controlled_launches: 108`. The reported 12 generation calls and 488,708 generation tokens are historical observations, not calls or tokens consumed by verification. The separate original transport preflight is outside those generation totals.

The evidence projection retains the failed first P attempt. P therefore has two attempts; B0, B1 and B2 each have one. See the artifact's provenance and omission records before treating it as a complete research archive.

## Actual baseline execution: B0

```sh
python3.11 tools/run_comparison.py setup --python .venv-runtime/bin/python
python3.11 tools/run_comparison.py run --condition B0 --output runs/B0
```

Setup verifies and extracts the pinned source, applies the two patches to separate checkouts, and checks the local isolation boundary. It actually runs 30 visible SymPy tests twice on each of the original and two candidates: six eligibility processes. The B0 command consumes those fresh receipts and performs the core fixed-order baseline selection; it does not repeat eligibility or make a model request.

On the curated recorded pair, both candidates passed the visible tests and the fixed-order baseline recommended C01. A fresh environment must establish its own eligibility result. Environment errors remain incomplete or unknown rather than being converted into candidate failures.

## Replay B1/B2/P without a model

After setup, execute all three frozen suites:

```sh
python3.11 tools/run_comparison.py replay --condition all --output runs/replay
```

Or run individual conditions into distinct new directories:

```sh
python3.11 tools/run_comparison.py replay --condition B1 --output runs/replay-B1
python3.11 tools/run_comparison.py replay --condition B2 --output runs/replay-B2
python3.11 tools/run_comparison.py replay --condition P --output runs/replay-P
```

Replay verifies the preserved test source and matching admission record, then executes each admitted test twice on the original and both candidate checkouts. It records new compiler controls, generated C sources, compiler/program outputs, function-reach evidence and process receipts. It uses the successful P attempt's frozen suite; the failed first attempt remains in the historical artifact but has no test to replay.

The recorded outcome is original **fail**, C01 **pass**, C02 **fail**, repeated twice for each suite. This is an expected comparison point, not an instruction to manufacture that result. Replay can produce unknown results when an environment or reach check fails. These fresh executions do not become new generation trials, replace the recorded selections, or establish a new independent E1/E2/E3 evaluation.

## New model generation

First complete setup. Supply an authenticated CLI that supports the flags in [`repair_comparison/provider.py`](../repair_comparison/provider.py) and access to the pinned `gpt-6-astra` model with `high` reasoning. Supply your own frozen independent evaluation manifest. It must cover `sympy__sympy-11400-curated` in `cases`, record `frozen_at` or `evaluation_suite_frozen_at`, and bind any evaluator source or fixture listed in `allowed_sources` or `fixture_files` by local path and SHA-256. The release includes the recorded evaluation summary. Keep the evaluation inputs outside the generation workspace.

Choose the all-condition command **or** the individual commands below. Each invocation must use a new output directory and consumes new model usage:

```sh
python3.11 tools/run_comparison.py generate --condition all \
  --allow-model-calls --codex "$(command -v codex)" \
  --evaluation-manifest /path/to/frozen-evaluation.json --output runs/live
```

```sh
python3.11 tools/run_comparison.py generate --condition B1 \
  --allow-model-calls --codex "$(command -v codex)" \
  --evaluation-manifest /path/to/frozen-evaluation.json --output runs/live-B1
python3.11 tools/run_comparison.py generate --condition B2 \
  --allow-model-calls --codex "$(command -v codex)" \
  --evaluation-manifest /path/to/frozen-evaluation.json --output runs/live-B2
python3.11 tools/run_comparison.py generate --condition P \
  --allow-model-calls --codex "$(command -v codex)" \
  --evaluation-manifest /path/to/frozen-evaluation.json --output runs/live-P
```

If `codex` is not on `PATH`, replace `"$(command -v codex)"` with the actual executable path. Authenticate with the CLI outside the repository. Use `--codex-home` if needed to point to a separate CLI configuration directory. The provider uses an isolated packet directory and explicit authentication/runtime allowances rather than giving the generation role the whole repository.

| Condition | Generation input and procedure |
|---|---|
| B0 | Existing visible tests; fixed-order selection among eligible candidates |
| B1 | Issue and original public code; ordinary test generation; original-only probing feedback |
| B2 | Issue, original public code and anonymous candidate code; candidate-aware test generation |
| P | Anonymous candidate differences → explicit supported scenario plan → test generation |

Each generated arm has at most **6 requests**, **250,000 total tokens**, **2 rounds** (initial plus one possible revision), **1 test / 1 property**, **60 controlled launch slots**, and **2 fresh final repetitions per version**. Compiler-internal descendants are contained but not counted as separate controlled launches. Tokens are checked from provider receipts; the limits are not hard server-side output caps. Missing usage closes further automatic calls instead of being treated as zero.

New generation preserves requests, responses, review decisions, refinement/retention decisions, raw executions, accounting and selection records. Rejected tests, invalid responses and fallbacks remain visible. It cannot reproduce exact model text deterministically and does not inherit the original experiment's independent correctness labels. No 108-suite study or silent model substitution is enabled by these commands.

## Validation and interpretation

```sh
python3.11 -m unittest discover -s tests -v
```

Unit checks, offline evidence verification, native replay and new model generation answer different questions. The recorded study is one curated development case. All successful generated arms selected the same candidate as B0; P received an extra attempt after its first failed. The records establish an inspectable working pipeline, not a superiority result, general repair correctness or deployment reliability.
