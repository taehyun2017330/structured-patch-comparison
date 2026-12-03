"""Prompts for the final study. Shared text is identical across arms; arms differ only in
what evidence they see (B1: issue+code; B2: +candidate diffs; P: +candidate diffs with a
required structured difference -> justified-expectation analysis before writing tests)."""

SYSTEM = ("You write small, executable Python regression tests for a bug report in an open-source "
          "repository. You never see the official fix or its tests. Output exactly what is requested.")

RUN_RULES = """\
## How your tests are executed
- Your module is saved as a standalone file and each `test_*` function is run in a fresh Python
  process with the repository root (/testbed, already installed) as the working directory.
  No pytest fixtures, no network, 60 s per function.
- Write at most {max_tests} test functions. Each must call the repository's public behavior
  described in the issue and end with assertions.
- Put the observed value in every assertion message, e.g. `assert got == want, repr(got)`.
- Django projects: at module top do
  `import django; from django.conf import settings`
  `if not settings.configured: settings.configure(INSTALLED_APPS=["django.contrib.contenttypes","django.contrib.auth"], DATABASES={{"default":{{"ENGINE":"django.db.backends.sqlite3","NAME":":memory:"}}}}, USE_TZ=True)`
  `django.setup()` (add apps/settings you need; define models with `class Meta: app_label = "contenttypes"`).
- Expected values must be justified by the issue text, documentation, or unambiguous semantics of
  the original code -- not by what a particular implementation happens to return.
"""

ISSUE_BLOCK = """\
## Repository
{repo}

## Issue
{issue}

## Original code (relevant excerpts, before any fix)
{context}
"""

CAND_BLOCK = """\
## Two anonymous candidate fixes (unverified; either, both or neither may be correct)
### Candidate 1
```diff
{c1}
```
### Candidate 2
```diff
{c2}
```
"""

TASK_B1 = """\
## Task
Write tests that check whether a fix correctly resolves the issue. Return one ```python block
containing the complete test module and nothing else.
"""

TASK_B2 = """\
## Task
Write tests that check whether a fix correctly resolves the issue, focusing on inputs where the two
candidates may behave differently so the tests can tell a correct candidate from an incorrect one.
Return one ```python block containing the complete test module and nothing else.
"""

TASK_P = """\
## Task (structured comparison)
Work in three explicit steps.
1. DIFFERENCES: list each behavioral difference between Candidate 1 and Candidate 2 (inputs or
   conditions under which they would produce different results), citing the changed lines.
2. JUSTIFIED EXPECTATIONS: for each difference, state which behavior is correct *and quote the issue
   text, docs, or original-code contract that determines it*. If nothing determines it, mark it
   AMBIGUOUS and do not test it. Also add the central scenario from the issue itself.
3. TESTS: write tests only for the justified scenarios, most decisive first.
Return a ```json block {{"differences":[{{"id":"d1","description":"...","justification":"quote or AMBIGUOUS","test":"test_name or null"}}]}}
followed by one ```python block with the complete test module.
"""

REVISE_B1 = """\
## Execution feedback (round 1)
Your module was executed on the ORIGINAL (unfixed) code:
{feedback}
A good test should fail on the original code because of the bug (not because of a mistake in the
test). Fix broken tests (import errors, wrong API usage, wrong setup). Return the complete revised
module in one ```python block, or reply exactly KEEP if no change is needed.
"""

REVISE_CAND = """\
## Execution feedback (round 1)
Your module was executed on the original code and on both candidates:
{feedback}
Fix tests that are broken (import errors, wrong API usage, wrong setup) rather than tests that
legitimately expose a defect. Do not change an expected value just to make a candidate pass; only
change it if the expectation itself was not justified. Return the complete revised module in one
```python block, or reply exactly KEEP if no change is needed.
"""

REVIEW = """\
You are an independent assertion reviewer. You see the issue, the original code, and a proposed
test module. You do NOT see any candidate fix or any execution result.

{issue_block}

## Proposed test module
```python
{module}
```

## Task
For each test function decide ADMIT or WITHHOLD. ADMIT only if (a) its inputs exercise the behavior
the issue is about or a direct consequence of it, and (b) every expected value is justified by the
issue text, documentation, or unambiguous semantics -- a correct fix must pass it. WITHHOLD if any
expectation is a guess about unspecified behavior, depends on one particular implementation choice
(e.g. exact wording of a message the issue does not specify), or tests something unrelated.
Return only a ```json block: {{"tests":[{{"name":"test_x","decision":"ADMIT"|"WITHHOLD","reason":"..."}}]}}
"""


# ---- Exploratory five-candidate mode (SEL_POOL5=1): same wording, N anonymous candidates ----
def cand_block_n(patches):
    parts = [f"## {len(patches)} anonymous candidate fixes (unverified; any number may be correct)"]
    for k, p in enumerate(patches, 1):
        parts.append(f"### Candidate {k}\n```diff\n{p}\n```")
    return "\n".join(parts) + "\n"


TASK_B2_N = """\
## Task
Write tests that check whether a fix correctly resolves the issue, focusing on inputs where the
candidates may behave differently so the tests can tell correct candidates from incorrect ones.
Return one ```python block containing the complete test module and nothing else.
"""

TASK_P_N = TASK_P.replace("between Candidate 1 and Candidate 2", "among the candidates")

REVISE_CAND_N = REVISE_CAND.replace("on the original code and on both candidates", "on the original code and on every candidate")


# ---- Coverage-driven arm (COV): same inputs as B2, goal = execute every changed line of both candidates ----
TASK_BND = """\
## Task (boundary values)
Write tests that check whether a fix correctly resolves the issue, focusing on inputs where the two
candidates may behave differently so the tests can tell a correct candidate from an incorrect one.
For every comparison, threshold, index, length check or numeric constant that either candidate adds or
changes, also test the values just below, exactly at, and just above the boundary, and empty, zero or
None inputs where they apply. Return one ```python block containing the complete test module and nothing else.
"""

TASK_COV = """\
## Task (coverage-driven)
Write tests that check whether a fix correctly resolves the issue. Aim to execute every line that either
candidate adds or changes, so that the tests exercise all of the new code. Return one ```python block
containing the complete test module and nothing else.
"""

REVISE_COV = """\
## Execution feedback (round 1)
Your module was executed on the original code and on both candidates:
{feedback}

## Coverage of the changed lines
{coverage}

Revise the module so that it executes more of the changed lines that are listed as not executed, and fix any
broken tests. Do not change an expected value just to make a candidate pass. Return the complete revised module
in one ```python block, or reply exactly KEEP if no change is needed.
"""

# Ablation of P's skip rule: same analysis, but ambiguous differences are tested with a stated best guess.
TASK_PALL = TASK_P.replace(
    "If nothing determines it, mark it\n   AMBIGUOUS and do not test it.",
    "If nothing determines it, mark it\n   AMBIGUOUS, say which behavior is more plausible and why, and test that behavior anyway.").replace(
    "3. TESTS: write tests only for the justified scenarios, most decisive first.",
    "3. TESTS: write tests for every difference, the justified ones first, then the ambiguous ones.")
assert TASK_PALL != TASK_P and "test that behavior anyway" in TASK_PALL and "every difference" in TASK_PALL
