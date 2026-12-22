# Protocol: does the Rate-Limit Stretcher keep Opus's pass rate at a fraction of the cost?

Status: **design registered, 2026-12-22, before any Stretcher code exists and before any run.** The commit
that adds this file locks everything below except the "Code lock" section, which is filled in by a second
commit after the code is built and before the first paid run. Later changes go in dated amendments at the
end and never edit the text above them.

## Claim under test

"Sending bounded coding tasks to Haiku 5.5, and handing them to Opus 5.6 when Haiku doesn't finish, solves
as many tasks as Opus alone, for at least 70% less."

## What is already known

- In the two gates, Haiku 5.5 and Opus 5.6 each solved the same 40 of 40 tasks, for $1.12 and $27.99.
  That result is why this test exists, so **those 40 tasks are not evidence here**.
- Replayed over the 40 saved Haiku runs, the planned escalation trigger (2 flat edit-test cycles, or an
  `edit_rollback`) fires in **none** of them. Plateau escalations will probably be rare or absent. The real
  safety net is the final test check, defined under arm B.
- The tasks are public, so any of these models may have seen the fixes in training. This affects both
  arms, and limits what the pass rates say about private code.

## Tasks

`evals/registrations/2026-12-22_stretcher_tasks.json` (sha256 starts `74f9eb7a19d9`), written by
`evals/stretcher_pool.py` (`851b82b058f9`) with seed 20261223. No task was in either gate, in their rejects,
or in the smoke run. The first 10 of each list are the primary tasks:

| Stratum | Rule | Available | Primary |
|---|---|---|---|
| single_file | rated "15 min - 1 hour"; gold patch touches 1 file | 20 listed | 10 |
| multi_file | rated "15 min - 1 hour"; gold patch touches 2+ files | 19 | 10 |
| hard | rated "1-4 hours" or ">4 hours" | 11 | 10 |

Single-file and multi-file tasks come from django, sympy, pytest and pylint. The 11 hard tasks are all that
SWE-bench Verified has left, and they come from sphinx, astropy, xarray and scikit-learn, which the harness
doesn't build yet and which may not build without Docker.

**Validation**, before any model runs, is the same as in gate 2: FAIL_TO_PASS red and PASS_TO_PASS green on
the task commit, all green with the gold patch, and the gold patch graded within 120 s. A task that fails is
replaced by the next reserve in its list, never fixed by hand. If the hard list runs out, tasks from
`hard_fallback` (the largest remaining single-file medium patches) fill the gap in order. They are reported
as "large medium", not as hard. The final 30 are written into the Code lock section before the first run.

The strata use the gold patch, so they are for reporting only. **The router never sees the stratum, the
rating or the gold patch**, only the prompt.

## Arms

Each task is run once per arm, with the prompt, permissions and test-visible setup of `swe_gate.py`. Both
arms of a task are run close together, in a seeded random order. Caps: 100 turns and 60 minutes per model
session, $6 for an Opus session and $2 for a Haiku session.

- **`arm_a_opus`**: one `claude -p` session on `claude-opus-5-6`. No reckon.
- **`arm_b_stretcher`**: `router.classify_task_tier` reads the prompt.
  - Tier 1 starts on `claude-haiku-5-5`. Tier 2 starts on Sonnet, with the exact model id fixed in the Code
    lock. Tier 3 goes straight to `claude-opus-5-6`.
  - The worker gets the slow-suite guardrail: run targeted tests, not the full suite.
  - The worker is stopped and the task **escalates to Opus** on any of: 2 consecutive flat edit-test cycles
    (`trajectory_plateau`), an `edit_rollback`, a reported ambiguity, a turn, budget or time cap, an edit to
    a test file, or **no passing run of the named failing tests, by the Stretcher's own check, at the end**.
  - Opus gets the task, the worker's diff and the reason for stopping. It continues in the same checkout.
  - The Stretcher's own check runs only the tests named in the prompt. PASS_TO_PASS stays hidden from it,
    because a real user wouldn't have that list. A regression it misses counts as a failure of arm B.

Arm B tests the routing and escalation pipeline. It does **not** test whether an interactive Opus session
chooses to delegate: Claude Code doesn't load MCP skills in `claude -p`, so that can't be run headless.

**Overhead probe (secondary).** The first 4 single-file and first 3 of each other stratum, 10 tasks, are
also run with an Opus parent session that has the skill's text in its system prompt and the
`stretch_delegate` tool. This measures what the parent spends to hand work over and review it. It can't
make the test pass or fail, but its cost is reported beside the headline wherever the headline appears.

## Outcomes

A task is solved if every FAIL_TO_PASS and PASS_TO_PASS test passes after the test files are restored.

**Success needs both:**

1. **Pass rate.** Arm B solves at most 1 fewer task of 30 than arm A.
2. **Savings.** Arm B's total cost is at least 70% below arm A's. Cost is the USD that Claude Code reports,
   summed over every session in the arm, including failed workers and escalations.

**Reported either way, with no threshold:** tasks solved on Haiku, on Sonnet and by escalation; escalations by
reason; plateau and rollback triggers; the tier the router gave each task, by stratum; Opus tokens used per
arm; wall-clock time per arm; McNemar's exact test and the discordant tasks by name; and the overhead probe.

**The savings estimate is also checked.** The product receipt will price the worker's own tokens at Opus
rates. On the gates that gave $28.83 against a measured $27.99. Here the same estimate is compared with arm
A's real cost, in total and per task. If the total is off by more than 25%, the receipt has to change.

## How much 30 tasks can show

Threshold 1 is a screen, not proof of parity. If arm B truly solves fewer tasks, and arm A solves all 30,
the chance of passing anyway is:

| True shortfall | Chance arm B still passes |
|---|---|
| 3 points | 77% |
| 5 points | 55% |
| 10 points | 18% |
| 15 points | 5% |

So a pass will be stated as "within 1 task of Opus on 30 tasks", never as "the same reliability as Opus".
Every prompt here also names its failing tests, which is the case the router is meant to send to Haiku. The
result says nothing about vague or design-heavy requests, and it can't show that the router is accurate.

**Dollars aren't plan quota.** Claude Code's docs describe session and weekly limits that are shared across
all models, plus model-specific ones such as an Opus limit. Moving work to Haiku should spare an Opus limit,
but it still draws on the shared ones, and this test doesn't measure at what rate. Results are stated in
API-equivalent dollars and Opus tokens. "Quota saved" isn't claimed.

## Failures of the harness

A run that dies for a reason outside the model (API error, build failure, grader fault) is rerun once for that
arm, and the rerun is recorded. If it fails again, the task is dropped from both arms and named. If more than
3 tasks are dropped, the test is void. Each agent's diff and transcript are kept so that any run can be
regraded. There is no peeking: neither threshold is evaluated until all runs are in, and no task or run is
added after that.

## Budget

At the gates' averages ($0.70 an Opus run, $0.03 a Haiku run), arm A costs about $21, arm B about $1 plus
$0.70 or more for each escalation, and the probe about $4 to $7. Expected total: **about $25 to $35**. The
runner stops at **$60** and reports the test as incomplete.

## Code lock

Third lock, 2026-12-22, after amendments 2 to 7 and before any paid run. The first two are in git history (commits
`6a02824` and `3cae9dd`). The tasks are the same as in the second. Full hashes are in [2026-12-22_stretcher_lock.json](2026-12-22_stretcher_lock.json).
`stretcher_ab.py run` refuses to start if any file, a task's content or the Claude Code version differs.

| File | sha256 starts |
|---|---|
| `src/reckon_mcp/__init__.py` | `ef42e2b2934e` |
| `src/reckon_mcp/brief.py` | `6068f360ba11` |
| `src/reckon_mcp/healer.py` | `043128502bc7` |
| `src/reckon_mcp/hooks.py` | `736e6436719e` |
| `src/reckon_mcp/ledger.py` | `bb69a097f1e3` |
| `src/reckon_mcp/placement.py` | `c5d0c6c0c9a3` |
| `src/reckon_mcp/plateau.py` | `c88228e2123c` |
| `src/reckon_mcp/pricing.py` | `03806bf75f28` |
| `src/reckon_mcp/router.py` | `05e8c4cc818f` |
| `src/reckon_mcp/routing.py` | `22c8b327bf57` |
| `src/reckon_mcp/server.py` | `fff9b0360844` |
| `src/reckon_mcp/shadow.py` | `d50baa9a3b74` |
| `src/reckon_mcp/stretcher.py` | `3d8d42709569` |
| `src/reckon_mcp/synthetic.py` | `eaadaf0de556` |
| `src/reckon_mcp/skills/rate-limit-stretcher/SKILL.md` | `ba6046d4b681` |
| `evals/stretcher_ab.py` | `a36b6e4724aa` |
| `evals/swe_gate.py` | `06c459c9d453` |
| `evals/plateau_miner.py` | `3cbd2c94c7a0` |
| `evals/registrations/2026-12-22_stretcher_tasks.json` | `74f9eb7a19d9` |
| the 30 task rows | `086ef4789f5d` |

Claude Code 2.1.354. Sonnet is `claude-sonnet-5-6`, capped at $4 a session. Haiku workers are handed back at
85,000 prompt tokens. The savings estimate is multiplied by 0.80.

| Stratum | Tasks |
|---|---|
| single_file | django-15382, django-12039, django-11087, pytest-7490, django-11265, django-15280, django-12663, sympy-24066, django-11292, sympy-12419 |
| multi_file | sympy-13091, sympy-17318, pylint-6386, django-15561, pylint-4661, django-15103, pylint-4604, django-14170, django-13121, pytest-5840 |
| hard | astropy-13579, sphinx-8548, sphinx-9229, sphinx-7590, sphinx-9461, scikit-learn-25102, astropy-13398, sphinx-11510 |
| large medium (fallback) | sympy-24443, django-15554 |

35 tasks were checked and 5 failed: django-11532, xarray-3993, astropy-14369, xarray-6992, pylint-6528.
Results are in [stretcher_validation_2026-12-22.json](../results/stretcher_validation_2026-12-22.json).

## Amendments

**1. 2026-12-22, before any paid run. A correction and two clarifications; no threshold changes.**

- *Wrong number.* "On the gates that gave $28.83 against a measured $27.99" used simplified cache pricing. With the
  prices the product uses, the estimate is **$34.76**, 24% too high. That is already close to the 25% limit set
  above, so the receipt may well have to change.
- *MCP servers.* Every session in both arms runs with `--strict-mcp-config`, so personal connectors can't add cost to
  either arm. The gates didn't do this.
- *Budget stop.* A run starts only if its caps can't take the total past $60, so the test can stop with less than
  $60 spent.

**The hard stratum is mostly not hard.** Only 3 of its 10 tasks are rated hard, and the other 7 are the registered
fallback. At least five of the rejected tasks failed on this machine's environments (missing or incompatible Python
packages), not on the task. They were replaced as the rule says, and no recipe was changed after validation
began. A result from this list says little about hard tasks.

**2. 2026-12-22, before any paid run and before any recipe was changed. Repairing the hard-task environments.**

Written because amendment 1's list has only 3 hard tasks. No model has seen any of the 30 tasks.

- *What may change.* Which packages, versions and build steps `swe_gate.py` uses for sphinx, astropy, xarray and
  scikit-learn. A recipe applies to a whole repo or a version range, never to one task.
- *What may not change.* The tasks, their tests, the grading, the validation rule, the 120 s limit, the order of the
  lists, the arms and the thresholds. No failing test is skipped or excused.
- *Then.* All 11 hard tasks are validated again with the final recipes, including the 3 that passed. The first 10
  valid ones in list order are used, and `hard_fallback` fills any gap, as before. The single-file and multi-file
  lists stay as they are.
- *After that,* a new code lock replaces the one above. The old one stays in git history.

**3. 2026-12-22, before any paid run and before the changes it describes. Two harness settings.**

Diagnosis showed amendment 1 was partly wrong: not every rejected task had a package problem. In astropy-14369 and
scikit-learn-25102 every test passes with the gold patch, but those repos force coloured output, which the result
reader can't parse. sphinx-11510 fails because macOS's temporary folder is a symlink. Amendment 2 covers neither, so:

- Tests are graded with `PYTEST_ADDOPTS=--color=no`. This changes how results are printed, not which tests run or what
  counts as a pass.
- Temporary folders are given by their real path, in grading and in both arms' sessions.

Both apply to every repo, so the tasks already chosen in the other lists are validated again as well. If one of them
fails now, it is replaced by the usual rule.

**4. 2026-12-22, before any paid run and before the change it describes. Where temporary folders go.**

Amendment 3 gave the wrong reason for sphinx-11510: real paths alone don't fix it. Docutils shortens a path to a
relative one when the file and the working directory share a top-level folder, and that test needs the full path. In
SWE-bench's containers the repo (`/testbed`) and the temporary folder (`/tmp`) don't share one. Here both were under
`/private`, so a correct fix would have failed for an agent too.

- Temporary folders now go under the user's cache folder, one per run, in grading and in both arms' sessions. This
  applies to every repo and replaces the second point of amendment 3.
- With only the temporary folder moved, sphinx-11510 passes with the gold patch and still fails without it.
- xarray-6992 stays rejected: 15 of its tests need `iris`, `cdms2` or other packages that aren't in the recipe, and
  `cdms2` is only on conda.

**5. 2026-12-22, before any paid run and before the code it describes. Changes from a full audit.**

The arms, the prompts, the thresholds and the order of the task lists don't change.

*Tasks*

- **pylint is added to the recipes that may be repaired** (amendment 2 left it out). `py==1.11.0` and `appdirs` are
  installed, and unpinned packages are resolved as of 2024-06-30, as for the other four repos. sphinx also gets
  `roman`, and xarray gets `iris`.
- The multi-file list is therefore picked again: the first 10 valid tasks in list order. This can swap tasks that were
  already chosen. No model has seen any of them.
- *Stricter rule.* A task is valid only if arm B's own check (the tests named in the prompt) also passes with the gold
  patch. Otherwise every Haiku run on it would be escalated whatever it did.
- *Two hard tasks stay out because of their data, not their packages.* xarray-3993 lists 4 tests as already passing
  that need the fix. astropy-14369 lists a test name cut off at a space, which also matches a test that needs the fix.
- Every task names at least one failing test, so every task has a check. Work without a test, lint or type-check
  command isn't in this test at all, not even as a control, and the result says nothing about it.

*Arm B*

- **New trigger, `context_cap`.** Haiku 5.5 costs 5 times as much for a request with more than 100,000 prompt tokens.
  A Haiku worker is handed back once its next request is projected to reach 85,000. In the gates 11 of 40 Haiku runs
  went past that, but they started at about 43,000 tokens because personal connectors were loaded. Workers here load
  none and start at about 10,000, and the largest growth in the gates was 62,000, so it should rarely fire.
  If it does fire it probably costs more than it saves: those 11 tasks cost $0.55 on Haiku and $9.51 on Opus, and the
  surcharge over all 40 runs was $0.04.

*Receipt*

- The estimate is now multiplied by **0.80**, because it came out 24% too high on the 40 gate tasks ($34.76 against
  $27.99). The 25% rule applies to this corrected number, since that's what the receipt shows. The uncorrected one is
  reported beside it. The factor comes from the gates, so this test is its first check on new tasks.

*Harness*

- Tests that hang are stopped after 15 minutes and count as failed. Before, they counted as a harness fault, so a model
  that broke a test into an endless loop would have had its task dropped instead of failed.
- A usage-limit, billing or sign-in error pauses the runner. It doesn't count towards dropping a task.
- The code lock covers every module of the package and the content of the 30 task rows, not only their ids.
- Also reported: how many tasks were kept on a worker that went past the product's own caps (40 turns, $0.50, 15
  minutes), which are lower than the caps here.

**6. 2026-12-22, before any paid run. The final task pool.**

- **8 hard tasks and 2 fallbacks**, against 3 and 7 in the first lock. The rejected hard tasks are xarray-3993,
  xarray-6992 and astropy-14369, for the reasons in amendments 4 and 5. Installing `iris` didn't change xarray-6992.
- The multi-file list gained pylint-6386 and pylint-4661 and lost django-11333 and sympy-19783. pylint-6528 is still
  rejected: 15 tests that should already pass fail with and without the fix. The cause wasn't found.
- 5 of the 8 hard tasks are from sphinx, so the hard stratum is narrower than its number suggests.
- *The router has seen one of the 30.* A dry run of the harness with a scripted fake model sent sphinx-11510 through
  it, and it answered Sonnet. The router wasn't changed afterwards. No real model has seen any of the 30.

**7. 2026-12-22, before any paid run and before the code it describes. Making the $60 stop hold.**

A pre-flight test killed the runner part-way against a fake API. Its agents kept running, nothing was on disk, and
money spent before an internal error was recorded as $0. The arms, prompts, tasks and thresholds don't change.

- Every start is written to disk first. A run that was cut off (stopped by hand, a crash, a restart) is priced from
  its transcripts, counted against the $60, and run again from scratch. It isn't a harness failure and drops nothing.
- Ctrl-C or a terminate signal stops every agent. A second one stops at once.
- Before each start, the runner sets aside the caps of that run plus $1.50 for each Opus session and $0.75 for each
  other one, because Claude Code checks its budget only after a reply has been paid for.
- A probe's workers can spend about $2 in total. Before, only the parent session was capped.
- The lock is checked again before every start. If Claude Code has updated itself, the runner pauses.
- `--stop-after N` pauses after N runs, to look for faults. `status` then shows faults and total spend, but no
  outcome or cost by arm. The one thing it says about outcomes is whether *every* run so far has failed, which would
  mean a broken harness. Neither threshold is evaluated before all runs are in.
- *Cost estimate.* $25 to $35 assumed the hard tasks cost what the gate tasks did. If they cost 2.5 times as much and
  a quarter of the tasks are escalated, the total is nearer $45. The $60 stop doesn't change. The probe runs last, so
  it's what would be cut.

**8. 2026-12-22, after all 70 runs, and before the code it describes. The receipt changes, as the 25% rule requires.**

This one was written with the results in view. It changes no outcome, threshold or run. The test passed both
thresholds; [the results](../results/stretcher_ab_2026-12-22/README.md) are reported separately.

- *What the check found.* On the 29 tasks a worker finished, the receipt's estimate was $9.65 and Opus really cost
  $15.64: 38% too low, past the 25% limit. The 0.80 from the gates didn't carry over to new tasks.
- *The change.* The factor goes from 0.80 to **1.00**, so the receipt shows the plain sum again.
- *Why not 1.30,* which fits these 29 tasks exactly? It would be 61% too high on the 40 gate tasks. The two sets
  disagree about the direction (best factor 0.81 on the gates, 1.30 here, and their 95% ranges don't overlap), so a
  factor fitted to either one is wrong on the other. Only 0.973 to 1.006 stays within 25% on both. At 1.00 the
  estimate is 24% too high on the gates and 23% too low here.
- *Why they disagree* isn't known. Taking the connectors out of the gate runs only moves 0.81 to 0.83. Workers here
  were told to skip the full test suite and the gate workers weren't, which may be part of it.
- *What this doesn't show.* 1.00 was chosen with both sets in view, so passing the 25% rule on them isn't a fresh test.
  The next paid run on new tasks is. Single tasks are far less certain: from 0.47 to 1.99 times Opus's real cost here.
- `report` keeps the registered check as it was, including `receipt_must_change: true`, and adds `now`: the same check
  with the factor the product uses today.
- Editing these files ends the third lock, which stays as the record of the code that ran. `run` refuses to start
  until there is a new one.
