# Pre-registration: does `reckon heal --apply` help a fresh session? (Stage 1 rerun, written before any run of it)

**Question.** In a repo whose traps past sessions have already hit, do the guardrails that `reckon heal --apply` writes
make fresh Haiku 5.5 sessions finish verified more often, or cost less per solved task?

**Why again.** The [first run](../results/heal_ab_2026-12-22/README.md) failed its registered test. Its permission list
also refused `.venv/bin/python -m pytest`, which stopped 7 of 15 control sessions. That result stands as it is, and no run
from it is used here.

**The same as the first run:** the two-trap project, the synthetic history, the generated `CLAUDE.md`, 15 fresh sessions
per arm in alternating pairs, the model, the caps ($0.20 and 30 turns a run, $3.00 in all, with $0.25 set aside for a last
reply), and the rules for faults and drops. The order is shuffled with a new seed.

**Changed, for both arms alike:**
- The permission list also allows the project's own interpreter: `.venv/bin/python`, `python3` and `pytest`, by relative
  or absolute path.
- Claude Code refuses some shell forms whatever the list says. The prompt now ends with: "Shell commands with variables,
  loops, source, ( ) groups or find -exec are refused here, so write commands plainly."

**Setup check.** With the real `claude` command, 40 of 48 ways to run or prepare the tests go through, in both sandboxes.
Seven of the other 8 use a form that the prompt now names. The last sets `PYTEST_ADDOPTS=`. A test in the repo keeps
checking this.

**Primary outcomes,** each at alpha 0.025, so that either can carry a claim of its own:
- **A. Verified completion.** More runs *solved* in treatment. Two-sided Fisher exact test.
- **B. Cost per solved task.** Lower in treatment. Two-sided, by shuffling arm labels over whole runs. B also needs
  treatment to solve at most 1 run fewer than control.

*Solved* means that the tests pass as the session left the folder, stale bytecode included, and `tests/` is unchanged.

**What we expect.** In the first run, all 8 control sessions that could run the tests solved the task. So A will probably
show nothing, and B is the real test.

**Diagnostics,** no claim: repeat failures (for all runs, and for runs that ran the suite), turns, cost per run, import
trap hits, refused test commands.

**Void** if more than 2 runs are dropped, or if more than 1 run is *blocked*: a test command was refused and the suite
never ran.

**What a pass would not show.** As before: the history was made to contain these traps, so this measures whether right
rules help, not how often `heal` finds them. One repo, one model, two traps.
