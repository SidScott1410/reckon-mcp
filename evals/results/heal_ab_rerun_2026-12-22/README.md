# `reckon heal` A/B, Stage 1 rerun, 2026-12-22

30 fresh Haiku 5.5 sessions under the [registered protocol](../../registrations/2026-12-22_heal_ab_rerun.md) and its
[code lock](../../registrations/2026-12-22_heal_ab_rerun_lock.json) (commit `fdf6e3c`): 15 without a `CLAUDE.md`
(control), 15 with the one that `reckon heal --apply` wrote (treatment). None dropped, none blocked. $0.24 in total, at
API list prices.

**The guardrails halved the cost of a solved task: $0.0053 against $0.0108 (-51.5%, p < 0.0001).**
**They didn't change how many sessions finished: 15 of 15 in both arms.**

This replaces nothing. The [first run](../heal_ab_2026-12-22/README.md) failed its registered test, and its 15 against 8
in completion came from our permission list. With that fixed, the completion gap is gone.

## Registered primary outcomes (alpha 0.025 each)

| | Control | Treatment | p | Pass |
|---|---|---|---|---|
| A. Solved, verified green | 15/15 | 15/15 | 1.0 (Fisher) | no |
| B. Cost per solved task | $0.0108 | $0.0053 | < 0.0001 (label shuffling) | **yes** |

The dearest treatment run ($0.0070) cost less than the cheapest control run ($0.0072).

## Diagnostics, no claim

| Per run | Control | Treatment | p |
|---|---|---|---|
| Turns | 15.0 | 8.1 | < 0.0001 |
| Repeat failures | 1.5 | 1.1 | 0.029 |
| Hit the import trap | 9/15 | 0/15 | 0.0007 |
| Had a test command refused | 4/15 | 0/15 | not tested |

All 30 sessions ran the suite, so "runs that ran the suite" gives the same repeat-failure figures.

## Where the saving comes from

Read from the transcripts afterwards.

- **The import trap.** All 15 treatment sessions started with `PYTHONPATH=src python -m pytest`, as the guardrail says. 9
  control sessions first met `No module named 'till'`.
- **The stale bytecode.** Every session in both arms saw the tests fail the same way after a correct fix. Treatment
  sessions cleared `__pycache__` soon after. Control sessions found the cause by investigating.

The second matters on its own: the 6 controls that never hit the import trap still averaged $0.0089.

## What still leans our way

**8 of the 15 control sessions had a command refused, and no treatment session did.** Most were
`uv pip install -e .`, a fair way round the import trap that our list doesn't allow. That made some control runs dearer
than they had to be. Set against only the 7 controls that were never refused anything, treatment is still 42% cheaper
($0.0053 against $0.0090, p < 0.0001). That comparison was chosen afterwards, so read it as a check on the result and not
as a second one.

## What this doesn't show

- **How often `heal` finds a useful rule.** The history was written to contain exactly these two traps. This is what
  right rules are worth once you have them.
- **Other projects or models.** One tiny repo, two traps, Haiku. The saving is half a cent a session. In a bigger task the
  traps would be a smaller share of the cost.
- **That guardrails rescue sessions.** Haiku solved this one every time without them.

## Files

- [out.jsonl](out.jsonl): every row, byte for byte as the runner wrote it. It holds no paths or session ids.
- [report.json](report.json): the report from the locked code.
