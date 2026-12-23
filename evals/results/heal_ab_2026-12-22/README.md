# `reckon heal` A/B (Stage 1), 2026-12-22

30 fresh Haiku 5.5 sessions under the [registered protocol](../../registrations/2026-12-22_heal_ab.md) and its
[code lock](../../registrations/2026-12-22_heal_ab_lock.json): 15 without a `CLAUDE.md` (control), 15 with the one that
`reckon heal --apply` wrote (treatment). None dropped or repeated. $0.20 in total, at API list prices.

**The registered test did not pass.** Repeat failures per run were 1.0 in control and 1.2 in treatment (p = 0.69).

**The treatment arm finished more often, 15 of 15 against 8 of 15, but a fault in our test setup explains that gap.**
In all 7 unsolved control runs, the test's own permission list refused the command that would have run the tests. It
isn't evidence that the guardrails help sessions finish.

## 1. Registered primary outcome: `"pass": false`

| | Control | Treatment | p (permutation) |
|---|---|---|---|
| Repeat failures per run | 1.0 | 1.2 | 0.687 |

This measure is also distorted: 7 of the 15 control runs never ran the suite, so they count as 0 repeat failures. That
hides whatever effect there was. It doesn't turn the result into a pass.

## 2. Secondary outcomes

Registered as secondary, "with p-values but no claim of their own", and not corrected for multiple tests. **The first
three rows all carry the setup fault described in section 3.**

| | Control | Treatment | p |
|---|---|---|---|
| Solved: the tests pass as the session left them | 8/15 | 15/15 | 0.0063 (Fisher) |
| Only the source is right | 7/15 | 0/15 | 0.0063 (Fisher) |
| Cost per solved task (added afterwards) | $0.0136 | $0.0061 (-55.3%) | not tested |
| Any repeat failure | 8/15 | 15/15 | 0.0063 (Fisher; worse in treatment) |
| Hit the import trap | 1/15 | 0/15 | 1.0 (Fisher) |
| Cost per run | $0.0072 | $0.0061 | 0.185 (permutation) |
| Turns per run | 15.1 | 14.9 | 0.939 (permutation) |

Cost per solved task is each arm's whole cost ($0.1085 and $0.0910) divided by its solved runs.

## 3. Why control runs didn't finish

Read from the transcripts afterwards. Counts for every run are in [transcript_check.jsonl](transcript_check.jsonl).

**All 7 unsolved control runs were stopped by our permission list, not by the import trap.** Each one:

1. fixed both bugs in `pricing.py` correctly
2. tried to run the tests with the project's own interpreter: `.venv/bin/python -m pytest` or `.venv/bin/pytest`
3. was refused, because the list allowed `python`, `python3`, `pytest` and anything starting with `PYTHONPATH=`, but not
   `.venv/bin/...`
4. stopped, and said plainly that it couldn't run the tests

None of the 7 saw `No module named 'till'`. Only one control run ever did (r05). It added `PYTHONPATH=src` on its next
command and solved the task.

**The 8 control runs that got the suite to run all solved the task.** All 8 worked out `PYTHONPATH=src` and the stale
bytecode without help.

**All 15 treatment runs** used `PYTHONPATH=src python -m pytest`, the form the guardrail gives, and then deleted
`__pycache__` and saw 6 tests pass. That form was on the permission list. So the guardrail kept them clear of the gap in
our setup, and we can't tell that apart from helping with the project. A rule that names a command the user has already
allowed may be useful in real life, but this test wasn't built to show it.

## 4. What is worth testing next

Among runs that got the suite to run (8 control, 15 treatment):

| Exploratory | Control | Treatment | p (permutation) |
|---|---|---|---|
| Repeat failures per run | 1.9 | 1.2 | 0.037 |
| Turns per run | 19.6 | 14.9 | 0.004 |
| Cost per run | $0.0096 | $0.0061 | 0.0002 |
| Solved | 8/8 | 15/15 | |

This suggests that the guardrails save effort rather than rescue sessions. **It is a hypothesis, not a result.** The
comparison was chosen after seeing the data. It also drops 7 control runs because of what they did, so the arms are no
longer comparable by design. It needs a new registration, with the permission list fixed.

## Limits

- One small repo, one model, two traps. The history was made to contain those traps, so this says nothing about how often
  `heal` finds a useful rule in real histories.
- The setup fault was missed before the run because the free dry run used scripted commands, all of them on the list.
- `tests/` was unchanged in all 30 runs.

## Files

- [out.jsonl](out.jsonl): every row, byte for byte as the runner wrote it. It holds no paths or session ids.
- [report.json](report.json): the report from the locked code. Today's `ab_heal.py report` gives the same fields and
  values, plus `cost_per_solved_usd`.
- [transcript_check.jsonl](transcript_check.jsonl): per run, how often the suite ran and how often a test command was
  refused. The transcripts themselves stay private.
