# Boundary-value arm (BND): plan, written before any BND run (Dec 3, 2026)

Why: on seeded faults, no arm caught more than 2 of 35 mutants that move a boundary (`<=`/`<`, `>=`/`>`).
Question: does telling the model to test boundary values fix that, and what does it cost in selection accuracy?

Arm: BND is B2 with one added instruction (prompts.TASK_BND): for every comparison, threshold, index, length check or
numeric constant either candidate adds or changes, test just below, at and just above the boundary, and empty, zero
or None inputs. Same model (Sonnet 5.5), inputs, revision step, blind reviewer, 60k token cap and selection rule as B2.

Issues: the same 282 Sonnet issues as COV (held-out 60, pair 3, pair 4). Seeded faults: the same mutants as before.

Measures (all exploratory, no confirmatory claim):
1. Boundary mutants caught by BND against B2 on the same issues (main question of this check).
2. All seeded mutants caught by BND against B2, on the issues where both ran.
3. Correct picks on decisive issues, BND against B2, exact sign test on disagreements.
4. Wrong and correct patches rejected, and tokens per issue.
We expect few boundary mutants (about 35), so measure 1 has low power. We will report the counts either way.
