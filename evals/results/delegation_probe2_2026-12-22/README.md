# Second delegation probe, 2026-12-22

38 runs under the [registered protocol](../../registrations/2026-12-22_delegation_probe2.md) and its
[code lock](../../registrations/2026-12-22_delegation_probe2_lock.json), run from commit `96fcd37`. They cost $14.07 at API
list prices. There were no faults, retries or dropped runs.

**All three results passed. With only the server's instructions, Opus delegated 14 of 15 bounded tasks, solved all of them,
and kept all 6 tasks it should keep.** The saving is modest: 14% on new tasks and 22% on the first probe's.

| | Delegated | Solved, with and without | Cost with the tool | Opus alone | Saving | Result |
|---|---|---|---|---|---|---|
| **New**, 5 unseen tasks | **4 of 5** (needed 4) | 5 and 5 | $1.92 | $2.24 | 14% | pass |
| **Old**, the first probe's 10 | **10 of 10** (needed 7) | 10 and 10 | $3.06 | $3.91 | 22% | pass |
| **Keep**, 6 tasks | **0 of 6** (at most 1) | not graded | $2.01 | | | pass |

Every task was solved in both arms, so cost per solved task shows the same savings. The p-values, which decide nothing, are 0.06
on New (the lowest 5 tasks can give) and 0.04 on Old.

## Before and after, on the same 10 tasks

| | First probe | This one |
|---|---|---|
| Delegated | 1 of 10 | 10 of 10 |
| Cost with the tool | $5.78 | $3.06 |
| Opus alone | $3.95 | $3.91 |

Opus alone cost nearly the same both times, so the change is on the tool's side. The wording and its place both changed, so
this can't say which mattered.

## The receipt overstates the saving

- **The price of Opus alone was 53% too high on the 3 new tasks a worker solved** ($1.70 against $1.11), and off by -25% to
  +108% on single tasks. On 8 old ones it was 9% too low. The protocol's limit was 25% on new tasks, so the README and the
  running totals now say this. The factor stays 1.00, as registered.
- **The larger gap is what the receipt leaves out: Opus itself.** *(Worked out afterwards.)* Over the 14 delegated tasks, the
  receipts add up to $4.16 saved. The real saving was **$1.15**. On the 11 solved tasks the workers cost $0.47, but Opus spent
  $2.84 on starting up, handing over and reviewing.
- 5 of the 14 delegations saved less than 2 cents or cost more than Opus alone.

## What Opus did after `solved`

11 runs had a solved delegation.

- **It rewrote 2 fixes**, both after naming a concrete defect, which the rule allows. In sympy-15976 the worker had reported
  that its fix dropped bold styling from some symbols, and Opus repaired that. The two diffs confirm it. In sympy-22080 Opus
  judged one case to be still wrong and moved the fix. That wasn't checked independently.
- **1 full-suite run by the registered count** (sympy-22080, 1,225 tests in chosen folders), not sympy's whole suite. 8 of 11
  ran at least one test command again.
- Opus spent $1.13 after `solved`, $0.40 of it on sympy-22080.

## Hand-backs

3 of 14 workers were handed back. All three tasks still ended up solved.

- **sympy-13647 and sympy-14531:** the fix passed the target tests, but Opus had given a whole test file as the check, and another
  test in it fails here anyway. This is the trap named in the registration. In sympy-14531 Opus also extended the fix.
- **sympy-13798:** the worker asked which of two formats was wanted. The test already settled it.

## What it kept, and why

- **django-11551**, the one new task not delegated: "The issue includes the exact replacement function." That is one of the
  rule's exceptions, so it isn't a mistake, though it counts against the 4 of 5.
- **django-13195**, not scored: "This changes cookie security attributes". It cost $0.52 against $0.42 alone.
- On three keep tasks Opus gave the rule's reason: two security, one undecided. On the other three it didn't mention delegating.
- **`needs_review` never came back**, so what Opus does with one is still untested.

Unlike in the first probe, the keep result now means something, because Opus delegated nearly everything else.

## What this doesn't show

- That it holds beyond these tasks: 5 new ones, all public sympy and Django bugs with a named failing test. An Opus that
  delegates half the time would reach 4 of 5 in 19% of tries.
- What happens in interactive sessions or on private code.
- That wrong calls are rare: an Opus that makes them 25% of the time still passes Keep 53% of the time.
- That delegated patches are safe. The scan misses most security mistakes.
- Effects on plan limits. Over the 14 delegated tasks Opus wrote 38% fewer output tokens and read 41% fewer from the cache.
  How a plan counts those isn't public.

## Run notes

The runs started without the Claude settings of the app they were launched from, as in a plain terminal. Test commands were
refused 6 times with the tool and 12 times without. No run was blocked by it.

## Files

- `out.jsonl`: one row per start and per finished run, as the runner wrote it.
- `report.json`: the registered report.

Diffs and transcripts aren't in the repo. Changing the receipt's text afterwards means that the code no longer matches the lock.
