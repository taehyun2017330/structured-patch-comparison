# Ablation of P's skip rule (PALL): plan, written before any PALL run (Dec 3, 2026)

Why: on the 316 decisive Sonnet issues that ran after the protocol was frozen, B2 picked the correct patch more often
than P (269 against 257, P lost 18 of 24 disagreements). Our explanation is that P marks some differences AMBIGUOUS and
does not test them, so it writes fewer tests that tell the patches apart. This ablation tests that explanation.

Arm: PALL is P with one change (prompts.TASK_PALL). P still lists differences and justifies expected values, but for an
AMBIGUOUS difference it states the more plausible behavior and tests it anyway, instead of skipping it. Everything else
matches P: model (Sonnet 5.5), inputs, revision step, blind reviewer, 60k token cap and selection rule.

Issues: the 316 decisive Sonnet issues (held-out 36, extension 58, pair 3 108, pair 4 114). Pilot issues are excluded.

Measures (exploratory, no confirmatory claim):
1. Correct picks, PALL against P and against B2, exact sign test on disagreements and Newcombe interval.
2. Issues with an admitted test that tells the patches apart, PALL against P.
3. Tests withheld by the reviewer, and admitted tests that pass on the developer's fix (validity).
4. Tokens per issue.
Reading: if PALL closes most of the gap to B2, the skip rule explains P's loss. If PALL stays near P, the cause is
elsewhere (for example the longer analysis or how the reviewer treats P's tests). We will report the result either way.
