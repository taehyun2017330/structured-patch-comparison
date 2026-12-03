# Talk script: Tests That Break Plausible Patches

Thursday Dec 3, 12:20 to 12:30. Aim for about 9 minutes of talking and leave time for questions.

| Part | Speaker | Slides | Time |
|---|---|---|---|
| 1. Problem and motivation, then the close | Tanushree | 1 to 4, then 16 to 17 | about 2:40 |
| 2. Method and main result | Taehyun | 5 to 10 | about 4:00 |
| 3. Why picks fail, other checks | Archit | 11 to 15 | about 2:35 |

Tanushree has the easiest part: the problem, why it matters, what changed since the midterm, and the takeaways. No statistics.
Taehyun has the hardest part: the method, the baselines, the pre-registered result with its confidence interval, and the
worked example. Archit covers the failure analysis and the robustness checks.

If you run long, say only the title line of slides 6, 13 and 15, and skip slide 16.

The main finding, said three times (slides 1, 8 and 17): **justifying expected values does not help, because a model that
sees both patches picks the correct patch as often or more often.**

---

## Tanushree, part 1

**Slide 1, cover (0:20).**
Hi, I'm Tanushree, and this is Taehyun and Archit. Our project asks a simple question. Two coding agents fix the same
GitHub issue, both patches pass the existing tests, and you can merge only one. How do you pick? The short answer is that
generated tests help a lot, but the extra structure we proposed did not help.

**Slide 2, the problem (0:35).**
Here is the setting. Agentless writes one patch and OpenHands writes another. Both pass the tests in the repository.
There is no reference fix yet, so earlier tools that compare a patch with the developer's fix do not apply. Our idea was
to find the inputs where the two patches behave differently, write tests for those inputs, and keep only expected values
the issue supports. Then we pick the patch that passes.

**Slide 3, how often it matters (0:35).**
First we checked how often this choice matters at all. Across ten real pairs of systems on SWE-bench Verified, exactly
one patch is correct on about one issue in five. On the rest, both patches are right or both are wrong, and no selector
can change anything. So every gain we report comes from that one-in-five slice.

**Slide 4, since the midterm (0:25).**
At the midterm we had one hand-picked SymPy case. Following the feedback, we moved to real patches from real agents, gave
every arm the same budget of 60k tokens, added baselines that use no model, and pre-registered one metric before running
the held-out issues. Taehyun will walk through the method and the main result.

## Taehyun, part 2

**Slide 5, method (0:50).**
We compare three ways to write tests. All three use the same model, at most three calls and 60k tokens, the same blind
reviewer and the same selection rule. B1 sees only the issue and the code. B2 also sees both patches. P, our method, sees
the same as B2, but it has to list how the patches differ, quote what decides the correct behavior, and test only what it
can justify. A reviewer that never sees the patches filters the assertions. We run the admitted tests twice on both
patches and pick the one with fewer failures. Ties go to the first patch, which is our B0 baseline.

**Slide 6, setup (0:25).**
The patches are the real Agentless and OpenHands submissions to SWE-bench Verified, both built on Claude 3.5 Sonnet. That
gives 458 pairs. The official hidden tests label each patch, and no model in our pipeline ever sees them. The
pre-registered metric is accuracy on the 36 held-out issues where exactly one patch is correct.

**Slide 7, baselines without a model (0:30).**
Before using any model, we tried cheap baselines. Picking the first patch is a coin flip. The existing tests barely help,
because both patches already pass them on most issues. The best method without a model picks the patch most like other
agents' patches, and it is right 60% of the time. That is the bar an LLM method has to clear.

**Slide 8, main result (1:00).**
This is the main result. On the 36 held-out issues, P picked the correct patch 29 times and B2 28 times. They disagreed on
only three issues, so the gap is noise. The 95% interval runs from minus 7.6 to plus 13.5 points. Both are far above the
18 we get by picking the first patch. On two other pairs of systems, with 222 issues, B2 was clearly better, 189 against
177. So our main finding is that justifying expected values does not help. A model that sees both patches picks as well
or better.

**Slide 9, example (0:40).**
Here is one case where P worked as designed. In this Django issue, the Agentless patch breaks `clear_url_caches`. B2
actually wrote the right test, but the reviewer withheld it because the issue does not mention that function. P justified
the test by pointing out that a public function should not break, so the reviewer let it through and P picked correctly.
This was rare, though. It happened on two issues and went the other way on one.

**Slide 10, what the tests did (0:35).**
So what did the tests do? Almost every arm wrote a test that reproduces the bug, but only about half of the issues got a
test that tells the two patches apart. The reviewer is a trade-off. Without it, B2 goes from 28 to 33 of 36, but correct
patches fail a test twice as often. Archit will explain why picks go wrong and how we checked the result.

## Archit, part 3

**Slide 11, why picks go wrong (0:35).**
We sorted every wrong pick by its cause. With Sonnet, the right test usually existed, and the reviewer threw it out. With
the open models, no test told the patches apart, or the tests crashed. An admitted test pointing to the wrong patch was
rare for every model. So the expected values are mostly right. What decides the result is whether the tests run and how
they are filtered.

**Slide 12, other models (0:30).**
With Sonnet, the tests raise correct picks from 50% to about 80%. With the open-weights models, picks stay near chance,
because most of their tests crash before testing anything. A common example is Django tests that need database tables.
P and B2 do not differ in a consistent way across models.

**Slide 13, other checks (0:30).**
We checked the result in several ways: more issues, other pairs of systems, repeated runs, smaller budgets, whether the
model remembers the fixes, and two sets of container images. Nothing we tried makes P better than B2. On the other pairs,
B2 wins because P writes fewer tests that tell the patches apart.

**Slide 14, what the brief asked for (0:35).**
The project brief asked a few more questions. B2's tests reject the most wrong patches, 73%, and every arm rejects about
7% of correct ones. We also tried a coverage-driven arm, where the model tries to run every changed line. It picked worse
than B2, so aiming tests at where the patches differ matters more than covering the new code. Finally, on small mutants
of the developer fixes, every arm caught 57 to 60%, but almost none of the boundary changes, such as less-than versus
less-than-or-equal.

**Slide 15, tie-breaking (0:25).**
One exploratory fix. We keep the reviewer, and when no test separates the patches, we fall back to the similarity vote
instead of the first patch. That brings B2 to 32 of 36 on the held-out set. On the new pairs it did not help B2, but it
raised P from 177 to 185. It is a reasonable tie-breaker, not a general improvement. Tanushree will wrap up.

## Tanushree, part 4

**Slide 16, the report (0:10, skip if short on time).**
The written report has the full tables, the cause of every wrong pick, the cost, and all the code and records.

**Slide 17, takeaways (0:35).**
To sum up. The choice between two patches matters on about one issue in five. Tests from a strong model pick well, about
80% against 50% for picking the first patch. Our structured method did not beat a model that simply sees both patches.
And the reviewer trades correct picks for protection against rejecting correct patches. Thank you, we are happy to take
questions.

---

## Likely questions

- **Why didn't P help?** P wrote slightly fewer tests that tell the patches apart. Its justifications changed the
  reviewer's decision on only a few issues, in both directions.
- **Isn't 36 issues too few?** Yes, the interval is wide. That is why we also ran 58 more issues, two other pairs of
  systems (222 issues), three repeat runs and three open models. B2 is never behind P by a clear margin.
- **Does Sonnet just remember the fixes?** It partly does, but accuracy is the same on issues it remembers and issues
  it does not.
- **Why keep the reviewer if it costs correct picks?** Without it, twice as many correct patches fail a test. In practice,
  rejecting a correct fix is costly. The vote tie-breaker recovers most of the lost picks.
- **What does it cost?** With Sonnet, a median of 126 seconds per issue for all three arms, and about 22k to 27k tokens
  per arm per issue.
