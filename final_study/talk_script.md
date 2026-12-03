# Talk script: Tests That Break Plausible Patches

Thursday Dec 3, 12:20 to 12:30. The script runs about 9 minutes, which leaves a little time for questions.

| Part | Speaker | Slides | Time |
|---|---|---|---|
| Motivation, goal, related work, and the conclusion | Tanushree | 1 to 5, then 18 and 19 | about 3:10 |
| Method and the main result | Taehyun | 6 to 11 | about 3:20 |
| What the tests did, and the other checks | Archit | 12 to 17 | about 2:40 |

Tanushree has the easiest part: the story, why it matters, related work and the wrap-up, with no statistics.
Taehyun has the hardest part: the method, the baselines, the pre-registered result and the worked example.
Archit covers why picks go wrong and the extra checks.

If you're running long, say just the first sentence of slides 15, 16 and 17.

---

## Tanushree

**Slide 1, title (0:20).**
Hi everyone, I'm Tanushree, and I'm presenting with Taehyun and Archit. Our project is about what you should do when
two coding agents both fix the same bug and you can only merge one of their patches.

**Slide 2, motivation (0:30).**
Here's the situation we care about. Agentless and OpenHands each write a patch for the same GitHub issue, and both
patches pass the repository's tests. Nobody has written the real fix yet, so there's nothing to compare against. Our
idea was to find the inputs where the two patches behave differently, write tests for those inputs, and pick the patch
that passes.

**Slide 3, how often it matters (0:30).**
Before building anything, we wanted to know how often this choice even matters. We looked at ten real pairs of systems
on SWE-bench Verified. Only about one issue in five has exactly one correct patch. On the rest, both patches are right
or both are wrong, so picking can't change anything. That one-in-five slice is where a selector can actually help.

**Slide 4, goal (0:30).**
So our goal was to test one specific idea. When a model writes a test, does it help to make it justify every expected
value from the issue or the original code? We compared that with a simpler approach, where the model just sees both
patches and writes tests. Before running the held-out set, we committed to one metric, which is how often each method
picks the correct patch on the 36 held-out issues where exactly one patch is correct.

**Slide 5, related work (0:40).**
A few lines of work are close to ours. SWE-bench gives us real issues and hidden tests, and we only use those tests to
score the picks. PatchDiff finds where a patch differs from the developer's fix, but in our setting that fix doesn't
exist yet. Agentless votes over many patches, and our baselines without a model come from that idea. CodeMonkeys is the
closest. There, a model writes tests that tell candidates apart, which is basically our B2 arm. What nobody had tested
is how the expected values in those tests get chosen, and that's the one thing we change. Taehyun will now walk you
through how we did it.

## Taehyun

**Slide 6, what changed since the midterm (0:20).**
Thanks. At the midterm we only had one SymPy issue that we picked by hand. Based on the feedback, we moved to real
patches from real agents, gave every method the same budget of 60,000 tokens, added baselines that don't use a model,
and fixed one metric in advance.

**Slide 7, method (0:45).**
We compare three ways of writing tests. B1 sees only the issue and the code. B2 also sees both patches. P, which is our
method, sees the same thing as B2, but it has to list how the patches differ, quote what decides the right behavior,
and only test what it can justify. Everything else is the same for all three. Each one gets a round to fix its tests,
and then a separate reviewer, which never sees the patches, decides which tests to keep. We run the kept tests on both
patches and pick the one with fewer failures. If it's a tie, we just take the first patch.

**Slide 8, data and metric (0:20).**
Our data is 458 issues where Agentless and OpenHands both submitted a patch to SWE-bench Verified. The official hidden
tests tell us which patch is right, but no model ever sees them. We used 24 issues as a pilot and kept 60 aside as the
held-out set.

**Slide 9, baselines without a model (0:25).**
First, how well can you do without a model at all? Picking the first patch is a coin flip. Running the existing tests
barely helps, because both patches already pass them. The best simple trick is picking the patch that looks most like
other agents' patches, and that's right about 60% of the time. That's the bar a model has to beat.

**Slide 10, main result (0:55).**
Here's our pre-registered result. On the 36 held-out issues, P picked correctly 29 times and B2 28 times. They only
disagreed on three issues, so that one-issue gap is just noise. The confidence interval on the difference runs from
about minus 8 to plus 14 points. Both are far above the 18 you get by always taking the first patch. Then on two other
pairs of systems, with 222 issues, B2 actually did better, 189 against 177. So our main finding is that making the model
justify its expected values didn't help. A model that simply sees both patches does at least as well.

**Slide 11, an example (0:35).**
This example shows the case where P did help. In this Django issue, the Agentless patch breaks a function called
clear_url_caches. B2 had actually written the right test, but the reviewer threw it out because the issue doesn't
mention that function. P explained that it's a public function the fix shouldn't break, so the reviewer kept P's test,
and P picked correctly. It's a nice story, but it only happened twice in the held-out set, and once it went the other
way. Archit will take it from here.

## Archit

**Slide 12, what the tests did (0:30).**
Thanks, Taehyun. So what did the tests actually do? Almost every method wrote a test that reproduces the bug, but only
about half of the issues got a test that tells the two patches apart. The reviewer turned out to be a real trade-off.
If we remove it, B2 goes from 28 to 33 out of 36, but correct patches get rejected twice as often.

**Slide 13, why picks go wrong (0:30).**
We went through every wrong pick and sorted it by cause. With Sonnet, the right test usually existed, and the reviewer
filtered it out. With the open models, the tests either crashed or never separated the patches. A test that pointed to
the wrong patch was rare for every model, so the expected values themselves were mostly fine.

**Slide 14, other models (0:25).**
We also ran three open-weights models. With Sonnet, the tests take you from 50% to about 80%. With the open models you
stay near chance, mostly because their tests don't run. A lot of those were Django tests that needed database tables
that didn't exist.

**Slide 15, other checks (0:25).**
We checked the main result in a few other ways, with more issues, other pairs of agents, repeated runs and smaller
budgets. None of them put P ahead of B2. On the other pairs, P actually lost most of the issues where the two disagreed.

**Slide 16, what the brief asked for (0:30).**
The project brief also asked for a few specific measures. B2's tests rejected the most wrong patches, about 73%, and
every method rejected around 7% of the correct ones. A coverage-driven baseline that tries to run every changed line did
worse than B2. And when we planted small bugs in the real fixes, every method caught about 60% of them, but almost none
of the ones that move a boundary, like changing less-than-or-equal to less-than.

**Slide 17, breaking ties (0:20).**
One tweak did help. If we keep the reviewer but break ties with the similarity vote instead of the first patch, B2 gets
32 of 36. On the new pairs it didn't help B2, but it did help P, so we see it as a reasonable tie-breaker rather than a
general fix. Tanushree will wrap up.

## Tanushree

**Slide 18, conclusion (0:40).**
So, to wrap up. The choice between two patches only matters on about one issue in five. When it does, tests from a
strong model help a lot, with around 80% correct picks against 50% for guessing. But our structured method, where the
model justifies every expected value, didn't beat a model that simply sees both patches. And the reviewer trades some
correct picks for not rejecting good patches. Everything is on GitHub, including the pre-registration and every run.

**Slide 19, thank you (0:05).**
Thank you for listening. We're happy to take questions.

---

## Likely questions

These are on backup slides 20 to 23, after the thank-you slide. Show one only if someone asks.

- **Why didn't P help?** P wrote a few fewer tests that tell the patches apart, because it skips differences it can't
  justify. Its justifications changed the reviewer's decision on only a handful of issues, in both directions.
- **Isn't 36 issues too few?** Yes, the interval is wide. That's why we also ran 58 more issues, two other pairs of
  systems with 222 issues, three repeat runs and three open models. P never came out clearly ahead.
- **Does Sonnet just remember the fixes?** It partly does, but accuracy is about the same on the issues it remembers
  and the ones it doesn't.
- **Why keep the reviewer if it costs correct picks?** Without it, twice as many correct patches fail a test. Rejecting
  a good fix is costly in practice, and breaking ties with the vote gets most of the lost picks back.
- **Are the tests' expected values right?** After the study, we ran every kept test on the developer's fix. 97% of P's
  tests passed, 96% of B2's and 95% of B1's.
- **Does this work with more than two patches?** On 97 issues with five candidates, B1, B2 and P were right 80, 80 and
  79 times, against 42 for picking the first patch.
- **What would you try next?** Tests aimed at boundary values, since almost none of the planted boundary bugs were
  caught. That run is going now for the final report.
- **What does it cost?** With Sonnet, about two minutes per issue for all three methods, and roughly 22k to 27k tokens
  per method per issue.
