# Stretcher A/B, 2026-12-22

70 runs on 30 SWE-bench Verified tasks, under the [registered protocol](../../registrations/2026-12-22_stretcher_protocol.md)
and its third code lock (commit `5929818`). Dollars are API list prices, not plan quota.

**Both thresholds passed.** The Stretcher solved as many tasks as Opus alone (at most 1 fewer was allowed) and cost
89.4% less (at least 70% was required). **But Opus never delegated by itself** in the overhead probe, so the saving
only applies when work is sent through the Stretcher.

| | Opus alone | Stretcher |
|---|---|---|
| Solved | 30 of 30 | 30 of 30 |
| Cost | $17.13 | $1.82 |
| Total agent time | 8,941 s | 1,393 s |
| Opus output tokens | 206,951 | 18,078 |

| Stratum | Tasks | Solved, both arms | Opus alone | Stretcher |
|---|---|---|---|---|
| single_file | 10 | 10 | $4.54 | $0.10 |
| multi_file | 10 | 10 | $5.56 | $0.11 |
| hard | 8 | 8 | $5.71 | $1.58 |
| large medium | 2 | 2 | $1.33 | $0.03 |

28 tasks were kept on Haiku and 1 on Sonnet. 1 was escalated to Opus (astropy-13398, on `context_cap`), and it cost
$1.26, most of the Stretcher's total. No harness failures, no dropped tasks. All 70 runs together cost $25.79.

## Overhead probe

Opus had the skill's text in its prompt and could call `stretch_delegate`. It solved 10 of 10 but **delegated 0 of 10**.

| Same 10 tasks | Cost |
|---|---|
| Opus with the skill and the tool (probe) | $6.84 |
| Opus alone | $5.32 |
| Stretcher | $0.11 |

In all 10 transcripts Claude Code had deferred the tool: Opus saw its name, but not its description or parameters, and
never looked it up. That is a likely cause, not a proven one. So the cost of handing over and reviewing is still unmeasured.

## sympy-13091, the slow one

| Arm | Time | Cost |
|---|---|---|
| Stretcher (Haiku) | 59 s | $0.02 |
| Opus alone | 2,477 s | $1.13 |
| Probe (Opus) | 3,280 s | $1.67 |

Nothing hung. In the probe, Opus made the fix in the first 42 seconds. It then ran almost all of sympy's test suite in four
background jobs and waited 38 minutes for them. Checking the failures took another 15 minutes, 10 of them on one command that
ran into a 10-minute limit. The fix was graded correct. Opus alone also ran broad suites. The Haiku worker is told to run
only the tests that cover its change; the Opus arm isn't. That difference is part of what this test compares.

## Savings estimate

The receipt's estimate was $9.65 against a real $15.64 on the 29 tasks a worker finished: 38% too low, past the 25%
limit. The factor is now 1.00 instead of 0.80, which gives $12.06, 23% too low. It was chosen after seeing these
results, so new tasks are needed to test it. See amendment 8.

## What this doesn't show

- Equal reliability. With 30 tasks, an arm that is truly 5 points worse still passes 55% of the time.
- Anything about vague, design-heavy or uncheckable work. Every prompt named its failing tests.
- Results on private code. These tasks are public and may be in the models' training data.

## Files

- `out.jsonl`: one row per start and per finished run, as the runner wrote it.
- `report.json`: `python evals/stretcher_ab.py report out.jsonl`. Everything except `estimate_check.now` is identical to
  what the locked code reported.

Diffs and transcripts aren't in the repo.
