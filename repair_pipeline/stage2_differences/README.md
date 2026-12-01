# Stage 2: difference to test

Entry: `run(manifest, provider, output, config)`; CLI: `python3 -m repair_pipeline stage2`.
The state machine is discover -> prioritize -> design -> review -> freeze ->
execute -> stop or one import revision -> fresh review -> execute -> stop.

`schemas.py` defines structured responses; `../prompts/` fixes reasoning/review
instructions; `../providers.py` records bounded stateless model calls. Inputs
contain public issue/original context and anonymous patch alternatives. Review
uses an allowlisted packet without candidate differences or execution outcomes.

The designer chooses behavioral contrasts, justified inputs/predicates and line
witnesses. The worker verifies mapping, actual callable identity, target reach,
observed values, repeated outcomes, and immutable check declarations. Syntactic
validation and a second model review do not prove semantic validity.

Stable failure/all-pass stop. Unknowns can receive one import-only repair; the
test-body AST, check declarations and witness requirements remain frozen. Every
unit receives a disposition including unsupported, budgeted out and unresolved.

Iterate on discovery, evidence retrieval, relevance, priority, admission and
revision policies here. Tests: `tests/test_pipeline_generation.py`, provider tests,
and `tests/test_pipeline_execution.py`. Re-freeze code/prompts for each new run.
