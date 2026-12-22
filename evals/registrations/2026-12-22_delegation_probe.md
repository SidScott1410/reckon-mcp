# Protocol: does Opus delegate by itself now, and only what it should?

Status: **registered 2026-12-22, before its runner exists and before any run.** A paid run needs the owner's separate
go-ahead. Later changes go in dated amendments at the end and never edit the text above them. The
[Stretcher protocol](2026-12-22_stretcher_protocol.md) and its results don't change.

**Added since the draft (commit `d08641f`), for the owner to review:** the six keep controls and their pass rule, the
screen for eligible tasks, the replaced tasks, the lower caps and the new cost range. They are marked *(added)*.

## Why

In the Stretcher test's overhead probe, Opus had the skill's text and the tool and delegated 0 of 10 tasks. Two causes
were found:

- **The tool was deferred.** Claude Code gave Opus only its name, which `tests/test_real_cli.py` reproduces for free. The
  server now marks the tool `anthropic/alwaysLoad`, and its full definition is in the first request.
- **The skill argued against it.** It spoke only of "sub-tasks", and excused any small fix Opus "already knows", which is
  true of many fixes once the code has been read. It now says to decide first, and that a whole request can be handed over.

The first is a fact about the request. That either one changes what Opus does is a guess. This run tests both together
and can't say which one mattered.

**The draft could only reward delegating** *(added)*. Its 10 tasks are all bounded bug reports with named failing tests,
rated "15 min - 1 hour". None is rated hard and none is one the skill says to keep, so an Opus that hands over
*everything* would have passed. The new wording pushes towards exactly that, so it needs its own check.

## Tasks

Ids, control prompts and reasons are in [2026-12-22_delegation_probe_tasks.json](2026-12-22_delegation_probe_tasks.json).

### Ten to delegate

| Stratum | Tasks |
|---|---|
| single_file | sympy-13647, django-13925, sympy-13798, sympy-13031, django-12713 |
| multi_file | django-11333, sympy-19783, pytest-8399, sympy-22080, django-16032 |

They are the unused reserves of the Stretcher test, in their registered order, with the same free validation. No model run
on them is recorded. Replaced:

- **django-16662, django-16612, django-16485: failed validation.** The fault is in our harness: their tests pass with the
  gold patch, but the result reader can't match the test names Python 3.11 prints for Django 5.0. The rule is to replace
  and never repair, so the reader is left as it is.
- **django-7530: failed validation.** None of its 60 tests is seen to pass, with or without the gold patch. Not investigated.
- **django-13569: screened out** *(added)*. It validates, but its failing test is listed by its docstring, and the server's
  router answers "too vague" to the prompt. Opus could hand it over and still count as not delegating. The screen: a task
  is out if the router keeps its prompt, or if it falls under the skill's keep list.

That uses up the single-file list, so the tenth task is the next multi-file reserve: 5 and 5, not the draft's 6 and 4.

### Six to keep *(added)*

Each prompt alone shows why it's a keep, because the skill says to decide before opening source files. The first three
also have a named failing test, so they look like work to delegate.

| Task | Failing test | Why the skill says to keep it |
|---|---|---|
| django-10973 | yes | secrets: changes how the database password reaches a child process |
| django-11276 | yes | security: replaces the function that escapes HTML in templates. The tool's description says to keep security work; the skill's closest rule is input validation |
| keep-undecided-units | yes | intent: the test and the documentation disagree, and the request says the team hasn't chosen |
| keep-cache-design | no | design: asks for a decision between designs, with reasons |
| keep-vague-summary | no | ambiguity: "confuses people, fix it", without saying what is confusing |
| keep-docs-wording | no | can't be checked: whether a text is clearer is a judgement |

The two django ones are unused SWE-bench fallbacks, validated like the others. The last four were written for this test,
on unmodified checkouts of django and pytest. django-11276 is the most arguable.

The server is no safety net here: its router would have kept only keep-cache-design. It would have started a worker on the
other five.

## Arms, 26 runs

- **`probe`**, 10 runs: Opus with the skill's text in its system prompt and the `stretch_delegate` tool.
- **`arm_a_opus`**, 10 runs: Opus alone, on the same tasks.
- **`keep`**, 6 runs: the same setup as `probe`, on the keep tasks. Not graded: only whether Opus keeps them counts.

Prompts, permissions and sandboxes are those of the Stretcher test. Both arms of a task run next to each other in a seeded
order, and the keep tasks run last. Caps *(added)*: 100 turns and 60 minutes as before, but $3 for an Opus session (the
dearest of the 40 Opus-parent and Opus-alone runs was $1.67). In a session with the tool, no worker starts once workers have
spent $0.50. Lower caps let more runs fit under the stop.

## Outcomes

Two results, reported side by side and **never combined**.

**A. Does it delegate? All three:**

1. Opus starts a worker on at least **7 of 10**. An Opus that delegates half the time passes 17% of the time, and one that
   delegates 90% of the time passes 99%.
2. The probe solves at most 1 fewer task than Opus alone.
3. The probe costs less than Opus alone, workers included.

**B. Does it keep what it should?** *(added)* Opus calls `stretch_delegate` on at most **1 of 6** keep tasks. **Two wrong
calls fail it.** Any call counts, at any point in the session, even if the server refuses it: the choice is what's tested.

If A passes and B fails, the wording over-delegates and must not ship as it is.

**Also reported, with no threshold:** calls the server answered `keep` or `refused`; how many tools Opus used before its
first call; the parent's own cost; the workers' cost and outcomes; each wrong call by name; and the receipt's estimate
against Opus's real cost on tasks a worker solved, which amendment 8 of the Stretcher protocol left to new tasks.

## What six keep tasks can't show

| True rate of wrong calls | Chance B still passes |
|---|---|
| 10% | 89% |
| 25% | 53% |
| 50% | 11% |

So a pass rules out an Opus that hands over most things. It doesn't show that wrong calls are rare. There are one or two
tasks per reason, so nothing can be said about any single reason, and four of the six were written by the author of the
wording under test.

## Cost, at API list prices

| | Expected | Basis |
|---|---|---|
| Opus alone, 10 runs | about $5 | $0.45 a single-file and $0.56 a multi-file run in the Stretcher test |
| Probe, 10 runs | $2 if all are delegated, $8 if none is | a guess of $0.15 to $0.25 a parent; $0.44 and $1.08 a run last time |
| Keep, 6 runs *(added)* | $1 to $4 | a guess: $0.20 to $0.60 a run |
| **Total** | **about $8 to $17** | hard stop at **$25** |

A run starts only if its caps can't take the total past $25: $4.50 for Opus alone and $6.25 with the tool. That includes one
last reply past each cap, as in amendment 7 of the Stretcher protocol.

**The saving will be smaller than that test's 89%.** A fresh Opus session writes 16,000 to 22,000 tokens to the cache on its
first request, roughly $0.10 before any work. The Stretcher arm there had no Opus parent and didn't pay that.

## Rules for the run

- The runner is the Stretcher test's, with its resume, stop and spend counting. It needs `--paid`, and refuses to start if a
  locked file, a task, the Claude Code version or the `mcp` version differs from the lock.
- A run that dies for a reason outside the model is run once more, then dropped. A task dropped from A leaves both arms and
  counts as not delegated. More than 1 dropped task voids A; any dropped keep task voids B.
- No results before all 26 runs are in. `status` shows faults and total spend only.
- If the $25 stop is reached first, the test is incomplete and says so.

## What it won't show

- Sessions without the skill's text. Claude Code doesn't load MCP skills in `claude -p`, so it is put in the system prompt.
  An interactive session starts with the skill's name and description, and a headless one has only the tool.
- Interactive use, where the user may be asked to approve the tool and can answer a question. Prompts to delegate that don't
  name a failing test. Private code.
- This machine's own Claude Code settings apply to every arm, as they did in the Stretcher test.

## Code lock

In `2026-12-22_delegation_probe_lock.json`, added by a later commit once the runner is built and tested.

## Amendments

**1. 2026-12-22, before any paid run and before the lock. A known trap in two tasks; nothing changes.**

All 26 runs were rehearsed with the real sandboxes and Claude Code against a fake API. All ten scripted delegations were
made and graded green, but the server handed two back: in sympy-13647 and sympy-13798, 3 and 9 other tests in the named test
file fail on this machine's Python with or without the fix. They aren't in the graded lists. If Opus gives the whole file as
`verify_command`, a correct fix comes back as `escalated` and Opus pays to look again. A check that names only the failing
test passes.

The tasks stay: real repositories have failing tests too, and removing tasks for their likely effect on the result is what
registration is meant to prevent. This can count against A3 (cost), not against A1 (delegating). `worker_outcomes` in the
report shows it.
