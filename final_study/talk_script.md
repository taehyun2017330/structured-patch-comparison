# Talk script: Tests That Break Plausible Patches

Thursday Dec 3, 12:20 to 12:30. The script runs about 9 minutes, which leaves a minute for questions.

| Part | Speaker | Slides | Time |
|---|---|---|---|
| Motivation, goal, related work, conclusion and who did what | Tanushree | 1 to 5, then 19 and 20 | about 3:00 |
| Method, main result, example and demo | Taehyun | 6 to 12 | about 3:20 |
| What the tests did, other checks and limitations | Archit | 13 to 18 | about 2:40 |

Tanushree has the easiest part: the story, why it matters, related work and the wrap-up, with no statistics.
Taehyun has the hardest part: the method, the baselines, the pre-registered result, the example and the demo.
Archit covers why picks go wrong, the extra checks and the limitations.

If you're running long, say just the first sentence of slides 15, 16 and 17.

The grading rubric for the talk gives 20 points to problem and approach, 40 to evidence, 20 to limitations and
questions, and 20 to communication and contributions. Slide 18 covers limitations, slide 20 says who did what, and
backup slides 21 to 25 answer likely questions.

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
We had two questions. First, can tests aimed at where the two patches disagree pick the right one? Second, does it help
to make the model justify every expected value from the issue or the original code? That second part is our own idea.
Before running the held-out set, we committed to one metric, which is how often each method picks the correct patch on
the 36 held-out issues where exactly one patch is correct.

**Slide 5, related work (0:30).**
The closest work is CodeMonkeys, where a model writes tests that tell candidate patches apart. That's basically our
both-patch baseline. PatchDiff does something similar, but it needs the developer's fix, which doesn't exist yet in our
setting. Agentless votes over many patches, and our baselines without a model come from that idea. None of these papers
vary how the expected values in the tests are chosen, and that's the one thing we change. Taehyun will now walk you
through how we did it.

## Taehyun

**Slide 6, study design (0:15).**
Here's how we set up the study. Both patches come from real agents, Agentless and OpenHands. Every method gets the same
budget, we compare against baselines that don't use a model, and we fixed one metric before running the held-out set.

**Slide 7, method (0:45).**
We compare three ways of writing tests. Issue-only tests come from a model that sees just the issue and the code.
Both-patch tests come from a model that also sees both patches. Our method, justified tests, sees the same thing, but it
has to quote what decides each expected value and only test what it can justify. Everything else is the same for all
three. Each one gets a round to fix its tests, and then a separate reviewer, which never sees the patches, decides which
tests to keep. We run the kept tests on both patches and pick the one with fewer failures. If it's a tie, we take the
first patch.

**Slide 8, data and metric (0:20).**
Our data is 458 issues where Agentless and OpenHands both submitted a patch to SWE-bench Verified. The official hidden
tests tell us which patch is right, but no model ever sees them. We used 24 issues as a pilot and kept 60 aside as the
held-out set.

**Slide 9, baselines without a model (0:25).**
We start with the baselines that don't use a model. Picking the first patch is a coin flip. Running the existing tests
barely helps, because both patches already pass them. The best simple trick is picking the patch that looks most like
other agents' patches, and that's right about 60% of the time. That's the bar a model has to beat.

**Slide 10, main result (0:50).**
Here's our main result. Tests aimed at where the two patches disagree work well. Over the 316 issues we ran after
freezing the method, both-patch tests picked the right patch 85% of the time. Always taking the first patch gets 45%,
the best trick without a model gets 61%, and tests that never see the patches get 79%. Our hypothesis was that making
the model justify every expected value would push this higher, and it didn't. Justified tests got 81%, and on the 36
issues we pre-registered, the two were within noise, 29 against 28.

**Slide 11, an example (0:25).**
Here's one case where justifying did help. The Agentless patch breaks a function called clear_url_caches. The
both-patch method wrote the right test, but the reviewer dropped it because the issue doesn't mention that function. Our
method explained why the function has to keep working, so the reviewer kept its test, and it picked correctly. This
happened on only two held-out issues, and once it went the other way.

**Slide 12, demo (0:20).**
Every pick in the study can be replayed like this from our saved records, without calling a model. This is the same
issue. You can see the both-patch method's deciding test being dropped, which makes it a tie, so it falls back to the
wrong patch. Our method keeps two tests that fail on the wrong patch and picks the right one. Archit will take it from
here.

## Archit

**Slide 13, what the tests did (0:30).**
Now let's look at the tests themselves. Almost every method wrote a test that reproduces the bug, but only about half
of the issues got a test that tells the two patches apart. The reviewer costs us some correct picks. If we remove it,
both-patch tests go from 85 to 89 percent over all 316 issues, but correct patches get rejected two to four times as
often.

**Slide 14, why picks go wrong (0:25).**
We went through every wrong pick and sorted it by cause. With Sonnet, the right test usually existed, and the reviewer
dropped it. With the open models, the tests either crashed or never separated the patches. A test that pointed to the
wrong patch was rare for every model.

**Slide 15, other models (0:20).**
We also ran three open-weights models. With Sonnet, the tests take you from 50% to about 80%. With the open models you
stay near chance, mostly because their tests don't run.

**Slide 16, other checks (0:15).**
We checked the main result with more issues, other pairs of agents, repeated runs and, for Qwen, smaller budgets. We
also made our method test the cases it couldn't justify, and it scored the same. None of these put justified tests
ahead of both-patch tests.

**Slide 17, what the brief asked for (0:35).**
The project brief also asked for a few specific measures. Both-patch tests rejected the most wrong patches, about 73%,
and every method rejected around 7% of the correct ones. A coverage-driven baseline did worse than both-patch tests. And
when we planted small bugs in the real fixes, every method caught about 60% of them, but almost none of the ones that
move a boundary. So we added a version of the both-patch method that is told to test boundary values. It picked about as
well, and it caught a few more boundary bugs, 4 of 31 against 1, so most still slip through.

**Slide 18, limitations (0:45).**
Our conclusions have some limits. The pre-registered set is small, and we chose to pool all 316 issues after seeing the
results. Sonnet can partly write the developer's fix from memory, but its picks were about as accurate on those issues
as on the rest. The hidden tests also miss some wrong patches, so a few labels may be off. We also checked other
explanations for why justifying didn't help. With Qwen, a smaller token cap gave the same result, so the cap wasn't
holding our method back. The open models didn't show a reliable gain either, so this isn't specific to Sonnet. And over
all 316 issues, justified tests lost 18 of the 24 issues where the two methods disagreed, which is too many to be noise.
Tanushree will wrap up.

## Tanushree

**Slide 19, conclusion (0:35).**
To wrap up, the choice between two patches only matters on about one issue in five. When it does, tests aimed at where
the patches disagree pick the right one 85% of the time, against 45% for guessing. Making the model justify every
expected value didn't add to that, which tells us the gain comes from finding the disagreement. And the reviewer costs
some correct picks, but it keeps good patches from being rejected.

**Slide 20, thank you and who did what (0:20).**
Here's who did what. Taehyun came up with the project and built the original pipeline. I ran the final study,
the experiments and the analysis. Archit helped with the code and ideation. We also used Claude Code for much of the
final-study code and drafting, and the report has the details. Thank you, and we're happy to take questions.

---

## Likely questions

These are on backup slides 21 to 24 after the thank-you slide. Slide 25 is the tie-breaking result. Show one only if
someone asks.

- **Why didn't justifying help?** Our method skips differences it can't justify, so it writes fewer tests that tell
  the patches apart. When we made it test those too, it found more, but its guesses on the unclear cases were often
  wrong, and it still got 258 of 316 against 257 before.
- **Isn't 36 issues too few?** Yes, the pre-registered interval is wide. That's why we pooled all 316 issues that ran
  after we froze the method. There both-patch tests beat justified tests, 85% against 81%, and won 18 of the 24 disagreements.
- **Does Sonnet just remember the fixes?** It partly does, but accuracy is about the same on the issues it remembers and the
  ones it doesn't.
- **Why keep the reviewer if it costs correct picks?** Without it, twice as many correct patches fail a test. Rejecting
  a good fix is costly, and breaking ties with the vote gets most of the lost picks back.
- **Are the tests' expected values right?** After the study, we ran every kept test on the developer's fix. 97% of justified
  tests passed, 96% of both-patch tests and 95% of issue-only tests.
- **Does this work with more than two patches?** On 97 issues with five candidates, issue-only, both-patch and justified tests were right 80, 80 and
  79 times, against 42 for picking the first patch.
- **What would you try next?** We already tried tests aimed at boundary values. They picked about as well as both-patch tests,
  211 against 217 of 258 issues, and caught 4 of 31 planted boundary bugs against 1 for the others.
- **What does it cost?** With Sonnet, about two minutes per issue for all three methods, and roughly 22k to 27k tokens
  per method per issue.
- **Is there a better tie-breaker?** If the tests tie, picking the patch most like other agents' patches gets both-patch tests from 28
  to 32 of 36. On new pairs it helped justified tests but not both-patch tests (backup slide 25).
