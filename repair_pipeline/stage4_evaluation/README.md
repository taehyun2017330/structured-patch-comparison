# Independent evaluation

Run this stage explicitly after stage 3 writes and hashes its selection. It never
generates tests, repairs, or selection feedback.

```text
python -m repair_pipeline.stage4_evaluation evaluate \
  --selection /path/to/selection.json \
  --plan /private/path/to/evaluation-plan.json \
  --output /private/path/to/new-evaluation-directory
```

The plan contains `selection_sha256`, `command` (an argv list), `python` (an
existing interpreter path), `evaluation_dir` (independent test fixtures), and
`checkouts` mapping `base`, candidate IDs, and `reference` to directories.
Only `{python}`, `{checkout}`, and `{evaluation_dir}` are command placeholders.
Use an absolute external adapter script path or `{evaluation_dir}/adapter.py`
for an adapter inside the fixture directory. Paths inside any candidate/control
checkout must use `{checkout}`. Literal absolute paths inside these input trees,
including `--option=/path` arguments, are rejected: fixture paths must execute
from the frozen snapshot and checkout paths must vary with the target. The
command runs in each checkout. No shell is used.

`selection.checkout_sha256` must bind base and candidates to the earlier stage's
source trees. `reference_sha256` binds the reference checkout. Optional
`evaluation_sha256` binds the independent fixtures before invocation. Common
integrity helpers omit `.git`, `__pycache__`, `.venv`, and `.pyc` files and reject
other symlinks. A fresh output directory preserves the selection, plan, fixture
snapshot, report, and individual stdout/stderr/process records.

Defaults are two fresh processes per checkout, a 60 second timeout per process,
pass exit code 0, failure exit code 1, base expected to fail, and a required
passing reference control. Set `repeats`, `timeout_seconds`, `pass_exit_codes`,
`failure_exit_codes`, `expected_base`, and `require_reference_control` explicitly
when freezing a study. `max_processes` can enforce a smaller execution ceiling;
the plan is rejected if the full planned evaluation exceeds it. `expected_tests`
can require an exact test count. A plan that explicitly omits reference validation
is a weaker diagnostic and records that protocol choice.
`max_output_bytes` defaults to 1 MiB for each output stream. Exceeding it stops
the adapter, preserves a clearly marked truncated log, and produces `unknown`.

The final nonblank stdout line must be a JSON receipt such as:

```json
{"evaluation_status":"pass","tests_executed":2,"failures":0,"errors":0,"skipped":0}
```

A failing receipt has `evaluation_status: "fail"` and positive `failures`.
Receipts must agree with the configured exit codes. Empty collection, malformed
output, exceptions, skipped tests, timeouts, inconsistent repetitions, or a
candidate collecting fewer/more tests than the controls produce `unknown`.
Invalid controls prevent all correctness scoring. Source or fixture mutation
stops further execution and invalidates the evaluation. The receipt is a trusted
adapter contract; it does not prove test quality. Native processes and file
hashes do not provide an adversarial sandbox or a fully hermetic environment.

`selection_success` scores the actual non-null `selected` candidate only.
`recommendation_success` separately scores a fallback recommendation. The pool
contains a successful candidate if any candidate passes the independent suite;
it contains none only if all complete and fail. Otherwise the pool status is
unknown. All conclusions concern the supplied suite, never global semantic
correctness.

`aggregate(records, expected_cases=[...])` accepts rows of the form
`{"case_id": ..., "arm": ..., "evaluation": <evaluation report>}`. The default
arms are `existing_tests_only`, `issue_only`, `patch_aware`, and `structured`.
Complete paired cases must share candidate hashes/order, checkout bindings,
independent evaluation protocol/fixture hashes, and four frozen selection
comparability hashes: `candidate_pool_sha256`, `generation_budget_sha256`,
`selection_policy_sha256`, and `protocol_sha256`. Missing arms, invalid controls,
contradictory candidate outcomes, or differing frozen conditions are excluded
with explicit reasons. Supply the expected case manifest to expose wholly
missing cases and exclude cases outside the frozen manifest. Known-outcome rates
exclude nulls and report their count; abstentions and recommendations remain
separate. This prevents unknown evaluation outcomes from becoming failures.
Paired `selection_success` metrics and `paired_recommendations` are separate:
an existing-tests-only arm with no unique evidence selection can still contribute
its frozen fallback recommendation to the latter comparison.

```text
python -m repair_pipeline.stage4_evaluation aggregate \
  --records /path/to/evaluated-rows.json \
  --expected-cases /path/to/frozen-case-ids.json \
  --output /path/to/new-comparison.json
```
