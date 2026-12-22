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

*To be filled in by a separate commit before the first paid run: sha256 of `router.py`, `stretcher.py`,
`plateau.py`, `ledger.py`, `healer.py`, `SKILL.md` and `stretcher_ab.py`; the Sonnet model id; the Claude
Code version; and the 30 validated task ids.*

## Amendments

None.
