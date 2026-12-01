# Stage 3: repair selection

Entry: `select(candidate_order, test_results)`; CLI: `python3 -m repair_pipeline stage3`.
Admitted completed tests eliminate failing candidates. Unknown evidence never
becomes a failure; any unresolved admitted evidence makes selection inconclusive.

The output distinguishes unique_survivor, tie, no_survivors, no_valid_tests and
inconclusive. `selected` is non-null only for a unique evidence-backed survivor.
`recommendation` records the separate deterministic fallback: first survivor for
a tie, first frozen candidate for no tests/no survivors, none when inconclusive.

The orchestrator adds case, pool, implementation, provider, protocol and source
bindings before locking selection for Stage 4. A unique survivor can still fail
independent evaluation. Do not substitute a ranking score for missing evidence.

Iterate on explicit selection/abstention policies here, using the same policy
across comparison arms. Tests: `tests/test_pipeline_execution.py` and orchestration.
