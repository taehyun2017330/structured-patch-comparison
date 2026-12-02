# Pre-registration: held-out evaluation

Committed to the `final-study` branch **before any held-out issue is run**. The git commit
timestamp of this file is the registration time.

## Question
On real pairs of LLM-generated patches that differ, does structured difference analysis with
justified expectations (P) pick the correct patch more often than candidate-aware test
generation (B2) at a matched budget?

## Candidates and labels
- Pairs: Agentless-1.5 vs OpenHands-CodeAct-2.1 (both Claude 3.5 Sonnet) on SWE-bench Verified.
  Excluded: missing or empty patches and textually identical patches. Fixed, label-blind order:
  C1 is the patch with the lower SHA-256 hash.
- Label: the official SWE-bench per-patch report (`resolved`), i.e. hidden FAIL_TO_PASS and
  PASS_TO_PASS tests. Labels are never shown to the generator or the reviewer.
- Held-out sample: 60 issues, drawn with seed 20261202 and disjoint from the pilot, stratified
  as 36 with exactly one correct candidate, 12 with both correct and 12 with neither.

## Primary metric (one)
**Selection accuracy on held-out issues where exactly one candidate is correct (n = 36):** the
share of issues where the selected candidate is resolved. This is the only stratum where a
selector can change the outcome. With 0 or 2 correct candidates every method is trivially
0% or 100%.

Primary comparison: **P vs B2**, paired by issue, exact two-sided sign test on discordant issues.

## Secondary (reported, not used for claims of superiority)
- P and B2 vs B1, B0 (fixed order), SIM (patch-consensus vote) and VOTE-x (expectation-free
  behavioral vote on arm x's generated inputs over 3 other systems' patches).
- The no-review ablation (`x-norev`): all generated tests, ignoring the reviewer.
- Test utility: issues with usable admitted tests, issues with a discriminating test, fallbacks.
- Tokens and calls per arm, and failures/errors.
- Overall accuracy on all 60 issues.

## Declared secondary runs (exploratory; same code, rules and metric)
- **Second generator:** the identical pipeline with `Qwen3-Coder-30B-A3B-Instruct-FP8`, served
  locally with vLLM (temperature 0.2) and used as generator and reviewer, on the same 60
  held-out issues. This tests whether the P vs B2 result holds across model families.
- **Extension set:** all remaining eligible exactly-one-correct issues not in the pilot or the
  held-out set (n = 58). Reported separately and pooled with held-out as exploratory; never
  substituted for the primary metric.

## Arms and budget (identical for B1, B2 and P)
- Model: `claude-sonnet-5-5` through the `claude` CLI with no tools, a custom system prompt and
  default reasoning.
- At most 3 calls: generate, one revision with execution feedback, blind review.
  **Hard cap: 60,000 tokens per arm per issue** (down from 250k; calls that would exceed it are
  skipped). At most 3 test functions, a 60 s per-function timeout, and 2 final repeats.
- B1 sees the issue and original-code excerpts. Feedback comes from the original code only.
- B2 additionally sees both anonymous candidate diffs (test hunks stripped). Feedback comes from
  the original code and both candidates.
- P sees the same inputs as B2 but must list the differences, give a quoted justification or
  mark each one AMBIGUOUS, and test only justified scenarios.
- Reviewer (all arms): sees the issue, the original code and the test module, but no candidates
  and no outcomes. It admits or withholds each test. An invalid review admits nothing.

## Selection rule (all LLM arms)
Use the admitted tests. Drop a test whose two repeats disagree on either candidate, and drop it
if both candidates raise the same non-assertion error. Select the candidate with fewer failing
tests. Ties, including no usable tests, fall back to C1 (= B0).

## Analysis code
`final_study/analyze.py` at this commit. Pilot issues are excluded from held-out results.
No prompt, rule, budget or code change after this commit applies to the held-out run. Any
deviation (crashes, rate-limit pauses, missing images) is reported with the affected issues
kept in the denominator. Failures count as the fallback pick.

## Pilot outcome at freeze time (20 of 24 pilot issues; 4 matplotlib issues retrying after a container fix)
No prompt, rule or budget was changed after the pilot. Changes were infrastructure only: a podman
storage option for images with high UIDs, image cleanup, a retry pass and a subscription-only guard.
On the 10 pilot issues with exactly one correct candidate: B0 7, SIM 6, B1 9, B2 10, P 10, VOTE-B2 10.
The arms disagreed on 6 of 20 issues. Because B2 is near ceiling on the pilot, we expect P vs B2 to
be underpowered; we report it as pre-registered whatever the outcome.
