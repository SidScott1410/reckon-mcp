# How we register evaluations

Applies to every registration written after 2026-12-22. Earlier ones keep the outcomes they were registered with. The
lessons come from the [heal A/B](../results/heal_ab_2026-12-22/README.md).

## Outcomes

**Primary**, for tests where a session has a task to finish:

1. **Verified green completion (`solved`).** The tests pass as the session left the folder, `tests/` is unchanged, and any
   held-out checks pass. A right fix that was never verified isn't solved. Fisher exact test, two-sided.
2. **Cost per solved task (`cost_per_solved_usd`).** The arm's whole cost, unsolved runs included, divided by its solved
   runs. Undefined if nothing was solved. Test it by shuffling arm labels over whole runs, so that a run's cost and its
   outcome stay together.

Say in advance which of the two decides, or that both must hold. If either alone is enough, use alpha 0.025 for each.

**Diagnostics, never primary:** repeat failures, plateaus and turns. Give repeat failures for all runs, and again for
**runs that ran the suite**, with the number of those runs in each arm. A session that never runs the tests has 0 repeat
failures, which looks like success. The second figure picks runs by what they did, so it explains a result and can't
prove one.

## Before paying

- **The setup must not decide the outcome.** List the ways a model may reasonably run the tests, including the project's
  own interpreter (`.venv/bin/python -m pytest`), and check with the real `claude` command that the permission list
  allows each one. A dry run with scripted commands doesn't show this.
- **Neither arm may be told something the setup rewards by accident.** If the treatment names a command, the control's
  likely alternatives must be allowed too.
- Record refused test commands per run. Say in advance how many make the test void.
- Check that the treatment reaches exactly the sessions it should.
- Commit the registration before the code, then lock the code by hash.

## After the runs

- The registered pass or fail is never changed. New measures go in new fields, marked as added afterwards.
- Read the transcripts of the unsolved runs before explaining them.
- Text above a registration's amendments is never edited. Changes get a dated amendment before they are used.

## Template

```markdown
# Pre-registration: <question> (written before any paid run)

**Question.**
**Sandbox and prompt.**
**Arms.** What differs, and nothing else.
**Primary outcomes.** Solved (Fisher) and cost per solved task (label shuffling). Which one decides, and at what alpha.
**Diagnostics.** Repeat failures for all runs and for runs that ran the suite; turns; refused test commands.
**Setup check.** The ways to run the tests that were tried against the permission list, and the limit that voids the test.
**Money.** Total cap, cap per run, allowance for the last reply.
**Faults.** Retries, drops, and how many void the test.
**What a pass would not show.**

## Amendments
```
