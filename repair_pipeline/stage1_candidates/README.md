# Stage 1: candidate pool

Entry: `prepare(case, output, config)`; public CLI: `python3 -m repair_pipeline stage1`.
Inputs are original source, public issue/context, existing local patches with
provenance, a trusted available-test receipt adapter and bounded pool configuration.
`available_tests.protected_paths` must name every original test, fixture and test
configuration path. Candidate edits under these paths are excluded, and suite
mutations during execution invalidate results. Directly named driver/interpreter
files are fingerprinted. The researcher must supply a complete declaration and a
trustworthy adapter; the pipeline cannot infer all custom discovery dependencies.
Output is a copied original/candidate pool, all screening outcomes, hash order,
optional lexical-diversity comparison and a complete syntactic hunk inventory.

No benchmark retrieval, repair generation or outcome-based candidate replacement
occurs. A plausible candidate passes the declared available suite twice; that
does not establish repair correctness. Ambiguous/new/deleted/renamed function
alignments are retained explicitly and can cause downstream abstention.

Iterate on collection adapters, screening policy and lexical pool comparison here.
Tests: `tests/test_pipeline_candidates.py`. Preserve source manifests and exclusion
reasons when changing selection policy; use new protocol/run versions.
