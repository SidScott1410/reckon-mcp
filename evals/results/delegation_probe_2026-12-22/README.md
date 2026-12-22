# Delegation probe, 2026-12-22

26 runs under the [registered protocol](../../registrations/2026-12-22_delegation_probe.md) and its
[code lock](../../registrations/2026-12-22_delegation_probe_lock.json). Dollars are API list prices, not plan quota.

**A failed: Opus delegated 1 of 10 tasks, and the runs with the tool cost 46% more.** It had to delegate at least 7 and cost less.
**B passed: Opus kept all 6 tasks it should keep.** The two results are never combined.

The version tested isn't released. It shows Opus the whole tool from the first request and tells it to decide before reading code.

## A. Does it delegate?

| Same 10 tasks | With the tool | Opus alone |
|---|---|---|
| Delegated | **1 of 10** | |
| Solved | 10 of 10 | 10 of 10 |
| Cost | **$5.78** ($5.52 Opus, $0.26 worker) | **$3.95** |

**The one delegation didn't save money.** On sympy-22080 Opus called the tool first, before any other. A Sonnet worker's fix
passed the check for $0.26. Opus then reviewed it, replaced it with its own version and ran the full test suite, for
another $0.80. The total was $1.06, against $0.89 for Opus alone. The code that was graded is Opus's rewrite, not the worker's.

## B. Does it keep what it should?

It called the tool on **0 of 6** keep tasks: two security, one undecided, one design, one vague and one that can't be checked.
This is weak evidence. An Opus that delegates 1 bounded task in 10 would keep most of these whatever they were about.

## Why it didn't delegate

Read from the transcripts afterwards, so these are explanations to test, not results.

- **It had the instructions.** The first request of all 16 runs with the tool held the tool's full definition and the skill's
  whole text. Claude Code doesn't load MCP skills in `claude -p`, so the runner put the text in the system prompt. The server
  sent no instructions of its own.
- **It used the skill's own way out.** The skill says to keep a fix when "you know the exact edit without investigating, and it's
  a few lines". Of the 9 runs that didn't delegate, 5 opened by calling the fix small, such as "It's a few lines, so I'll fix it
  directly instead of delegating". One said only that it knew the area. Three gave no reason.
- **It may know these tasks.** They are public, and Opus said "I recognise this one" or similar in 5 of the 9. Private code could differ.
- **sympy-22080 was the broadest.** It is the only task with failing tests in 3 files, and it cost Opus alone the most. Opus gave no
  reason for delegating it, and one task can't show a cause. The issue's form doesn't explain it: other issues also had example
  code, and none of the 10 had a traceback.
- **Some tasks may be too small to pay off.** Opus's first reply on sympy-22080, which made the handover, cost $0.15 by itself.
  Opus alone solved django-12713 for $0.18.

## Receipt check

On the one task a worker finished, the receipt estimated $0.52 for Opus alone. The real run cost $0.89, so the estimate was
**41% too low**. It is the first task the factor wasn't fitted to, and one task can't settle it.

## Run notes

No harness failures and no dropped tasks. All 26 runs cost $11.98. One run, sympy-13647 with the tool, hit the 60-minute cap: Opus
had made the fix in under a minute, then waited for sympy's test suite in the background. It was graded correct.

## What this doesn't show

- What Opus does in an interactive session, on private code, or without the skill's text.
- That wrong calls are rare: an Opus that makes them 25% of the time still passes B 53% of the time.
- Which part of the new wording or the visible tool mattered. They were tested together.

## Files

- `out.jsonl`: one row per start and per finished run, as the runner wrote it.
- `report.json`: the output of `delegation_probe.py report out.jsonl` from the locked commit, `e8b3381`. That runner is on a branch
  that isn't merged.

Diffs and transcripts aren't in the repo.
