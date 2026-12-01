Synthetic pipeline engineering fixtures

One command runs both projects through all four stages and saves the complete
synthetic inputs, model packets, raw process records and evaluation controls:
  python3 examples/pipeline/run_demo.py --output /absolute/new/complete-demo
The model is a deterministic fake. No real-model calls are made.

create_demo.py creates two independent tiny Python projects in a NEW directory:
- interval_ops.clamp, a numeric function with an inclusive-bound contract;
- text_rules.PrefixCleaner.remove, a bound method removing one exact prefix.
Each project has two SHA256-ordered local patch files. Both repairs and the base
pass a sparse available suite. A public example supports a generated distinction.
Reserved fixture tests distinguish the correct repair and validate failing base
and passing reference controls after selection is locked.

fixture_model.py is a deterministic FAKE model adapter. It parses PUBLIC_EXAMPLE
JSON supplied in the issue and emits fixed-schema discover/design/review replies.
It does no model reasoning, inference, repository lookup, or network access.
Its review reply is simulated admission, not independent judgment. Zero token
counts describe this non-model fixture only; cost is null/unknown. These runs are
engineering checks, never evidence of LLM effectiveness, novelty, or benchmark
success. The second domain checks generic plumbing; it is not a research case.

Create inputs without executing tests or model calls:
  python3 examples/pipeline/create_demo.py /absolute/new/demo-inputs

The JSON result contains provider_file, protocol_file, and cases. Pass only a
case's case_file to Stage 1. Its base and context files contain only public data.
Do not pass demo-inputs.json or private/ files to generation. Keep evaluation_plan,
reference_dir, private engineering expectations, and independent tests on the
Stage 4 side until the selection artifact is locked. The evaluation plan template
requires the caller to bind selection_sha256, checkouts, and reference_sha256.
Absolute paths are regenerated for the current checkout and Python interpreter.

The supplied plans bound every subprocess to five seconds and two repetitions.
The Stage 2 fixture budget permits two units, one revision, 24 test processes,
and 12 adapter requests; these fixtures normally need one unit and no revision.
The adapter intentionally rejects unsupported marker shapes or revisions rather
than pretending to generalize to arbitrary issues. Actual pipeline modules do
not parse this marker and contain no rules specific to either fixture domain.
