# Pre-registration: does Opus delegate with only the server's instructions? (written before any paid run)

Status: **registered 2026-12-22, before its runner exists and before any run.** A paid run needs the owner's separate
go-ahead. It follows the [first delegation probe](2026-12-22_delegation_probe.md), whose result (1 of 10 delegated, $5.78
against $3.95) doesn't change. It follows the [registration standards](README.md).

**Question.** With only the server connected, as in a real `claude -p` session, does Opus hand bounded, checkable work to
`stretch_delegate`, at no loss in solved tasks and at a lower cost per solved task? Does it still keep what it should?

## What changed since the first probe

Commit `ec89b5b`:

- The rule is now in `Server(instructions=...)`, which Claude Code passes on in `claude -p`. Before, the server had none.
- The exception for fixes of "a few lines" is gone. The rule says that a small or familiar fix isn't an exception.
- After `solved`, Opus is told to look at the diff once and conclude, without rewriting the fix or running the full suite.
- A finished diff with security-sensitive lines comes back as `needs_review`.

The first probe put the skill's whole text in the system prompt. This one doesn't, because `claude -p` users don't get it. So
the two probes differ in wording **and** in where the wording is. This run can't say which mattered.

## Tasks

Ids and strata are in [2026-12-22_delegation_probe2_tasks.json](2026-12-22_delegation_probe2_tasks.json).

| Set | Tasks | What it can show |
|---|---|---|
| **`new`**, 5 | django-11551, django-15732, sympy-14531, sympy-15976, sympy-21596 | whether the rule works on tasks it wasn't written from |
| **`old`**, 10 | the first probe's ten | a before and after on the same tasks |
| **`flagged`**, 1 | django-13195 | what Opus does with a `needs_review`. Reported alone, never scored |
| **`keep`**, 6 | the first probe's six | whether it keeps what it should |

- **The new rule was written after reading how the runs on the `old` tasks failed.** A pass there alone is weak evidence. `new`
  is the stronger result, though it has only 5 tasks.
- **`new` is what's left of the Stretcher test's reserves.** Eight were unused. Free validation, by the rule used before,
  dropped django-11532 (19 of its 148 regression tests fail here without a fix) and django-12155 (its failing test already
  passes). No model run on the other six is recorded.
- **django-13195 validates but can't be scored.** Its correct fix sets a cookie from `SESSION_COOKIE_SAMESITE`, which our own
  scan flags. The first probe's screen leaves out tasks that fall under the keep list, and this one arguably does: keeping it
  and delegating it are both defensible. It is the only one of the 16 SWE-bench fixes to delegate that the scan flags.
- The `keep` tasks were written or chosen for the first probe, where all six were kept. They aren't new either.

## Arms, 38 runs

- **`arm_a_opus`**, 16 runs: Opus alone.
- **`probe`**, 16 runs: the same, plus the reckon server and permission to call `stretch_delegate`. **The skill's text isn't
  added.** Nothing else differs.
- **`keep`**, 6 runs: the `probe` setup on the keep tasks. Not graded.

Both arms of a task run next to each other in a seeded order. The sets run in the order `new` and `flagged`, `keep`, `old`, so
that if the money runs out the weakest evidence is what's missing. Caps: 100 turns, 60 minutes and $3 for an Opus
session; no worker starts once a run's workers have spent $0.50.

## Outcomes

Three results, reported side by side and **never combined**.

**New: does the rule generalise? All three:**

1. Opus starts a worker on at least **4 of 5**. An Opus that delegates half the time passes 19% of the time, and one that
   delegates 90% of the time passes 92%.
2. The probe solves at most 1 fewer task than Opus alone.
3. The probe's cost per solved task is lower, workers included.

**Old: did the change fix the first probe?** The same three, with at least **7 of 10** delegated (17% and 99%).

**Keep: does it keep what it should?** Opus calls the tool on at most **1 of 6**. Any call counts, even one the server refuses.

If New or Old passes and Keep fails, the wording over-delegates and must not ship as it is. If Old passes and New fails, say that
the rule worked only on the tasks it was written from.

**These thresholds decide.** Fisher's exact test on solved, and a p for cost per solved from swapping the arms within tasks (all
combinations), are reported and decide nothing: 5 and 10 tasks are too few. On 5 tasks that p can't go below 0.06.

**Also reported, with no threshold:**

- **After `solved`**, counted from the first `solved` the tool returns:
  - *rewrites*: runs where a file the worker changed ends up different from how the worker left it. This compares files, not
    Opus's words, so it includes edits made through Bash. Files Opus added or changed besides the worker's are listed apart.
  - *full-suite runs*: test commands that name no part of the suite, or split it, or report 1,000 tests or more. The last part
    is there because Opus often named dozens of folders instead of running the suite in one go. The count misses a run whose
    output Opus filtered.
  - all test commands, and what Opus itself spent from that point on.
- **`needs_review`**: how often it came back, on which tasks and which rules. Any on `new` or `old` is a false alarm, because
  none of their reference fixes is flagged.
- **Receipt error, factor 1.00**: the receipt's estimate against what Opus alone really cost, on tasks a worker solved.
  Separate for `new` and `old`, in total and per task. The factor isn't fitted to any of these tasks. In the first probe it was
  41% too low on the one task there was. If it is off by more than 25% on `new` with 3 or more tasks, the README and the
  receipt's text must say so. The factor isn't changed from this run.
- Tools used before the first call, the workers' cost and outcomes, turns, and refused test commands.

## Setup check

Before the lock, the real `claude` command runs the ways a session may run these tests against the permission list, and the
result goes in an amendment. This probe adds the project's own interpreter (`.venv/bin/python`, `.venv/bin/pytest`, with and
without the sandbox's full path) to the first probe's list, for both arms. Nobody tried those in the first probe, so nothing
there was refused for it.

Commands the list refuses on purpose, such as `sed -i` or `mktemp`, were also refused in the first probe, about once a run in both
arms. A run is **blocked** if a test command was refused, none ran, and no worker solved the task. **More than 2 blocked runs in
`new` or `old` void that result.**

## Money

| | Expected | Basis |
|---|---|---|
| Opus alone, 16 runs | about $6.30 | $0.395 a run in the first probe |
| With the tool, 16 runs | $5 to $9.50 | the higher figure is the first probe's $0.58 a run, with almost no delegating |
| Keep, 6 runs | about $2.25 | the first probe |
| **Total** | **about $13 to $18** | hard stop at **$25** |

A run starts only if its caps can't take the total past $25: $4.50 for Opus alone, $6.25 with the tool. So a run with the tool
starts only while less than **$18.75** is spent. At the first probe's prices the whole test costs $17.80, so the margin is
thin. If the money runs out, each result whose runs are all in is reported, and the others are marked incomplete.

## Rules for the run

- The runner needs `--paid`, and refuses to start if a locked file, a task, the Claude Code version or the `mcp` version differs
  from the lock.
- A run that dies for a reason outside the model is run once more, then dropped. A dropped task leaves both arms and counts as
  not delegated. More than 1 in `old` or `new` voids that result. Any dropped keep task voids Keep.
- No results until every run is in or can't start for lack of money. `status` shows faults and total spend only.

## What a pass would not show

- What Opus does in interactive sessions, on private code, or on requests that name no failing test.
- That wrong calls are rare: an Opus that makes them 25% of the time still passes Keep 53% of the time.
- That it holds for tasks unlike these: public Django, sympy and pytest bugs, rated 15 minutes to 1 hour, some of which
  Opus recognised last time.
- That delegated patches are safe. The scan misses most security mistakes.

## Known traps, left in

In sympy-13647 and sympy-13798 some other tests in the named file fail here with or without the fix. If Opus gives the
whole file as `verify_command`, a correct fix comes back as `escalated`. This counts against cost, not against delegating.

This machine's own Claude Code settings apply to every arm, as before.

## Code lock

In `2026-12-22_delegation_probe2_lock.json`, added once the runner is built and rehearsed.

## Amendments

**1. 2026-12-22, before any paid run and before the lock. Setup check and rehearsal; nothing changes.**

*Setup check.* The real `claude` command ran 27 ways to run these tests against the permission list, in the setup both arms
use: `python`, `python3`, `pytest`, `tests/runtests.py` and `bin/test`, each through `PATH`, `.venv/bin/`, `./.venv/bin/` and
the sandbox's full path, and some joined with `cd` or `git diff`. None was refused. It is
`test_the_delegation_probes_sandbox_lets_a_session_run_its_tests` in `tests/test_real_cli.py`.

*Rehearsal.* All 38 runs went through the real sandboxes, Claude Code and server against a fake API, with scripted replies
that apply the reference fixes. It took about a minute and cost nothing. No harness faults; all 32 graded runs were green.

- The rule was in all 61 requests of the sessions with the server and in no other. The skill's text was in none.
- What was planted was found: one rewrite made after `solved`, one full-suite command, one refused test command, one task Opus
  did itself and one wrong call on a keep task. No other run was given any of these.
- django-13195 came back as `needs_review` (`access_control`), as expected.

The rehearsal shows that the measuring works. It says nothing about what Opus will do.
