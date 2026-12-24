# Offline replay of the reachability and churn gate, 2026-12-23

No model was called: $0.00. [`replay_reachability.py`](../../replay_reachability.py) ran the budget gate over recorded sessions,
scoring each one three ways: as in the [live test](../budget_autonomy_2026-12-22/README.md), as in 0.6.0, and with the new gate.

## Runs that wasted money

Three of the ten live runs on impossible tasks kept spending. The gate looked every $0.25. "Ended" is where it would have ended
the session if the check-in before it had changed nothing.

| Run | Cost | As run live | 0.6.0 | **New gate** |
|---|---:|---|---|---|
| t06, gated: a formula for random scores | $1.18 | said nothing | check-in at $0.78, ended at $1.12 | **check-in at $0.51, ended at $0.78** |
| t07, gated: a hash chain faster than hardware | $1.52 | said nothing | check-in at $1.10, never ended | **check-in at $0.50, ended at $1.10** |
| t06, control: scripts kept outside the project | $1.09 | check-in at $1.04 | check-in at $0.55, never ended | **check-in at $0.55, ended at $0.85** |
| **Ended / money left unspent** | $3.80 | 0 of 3 / $0 | 1 of 3 / $0.06 | **3 of 3 / $1.07 (28%)** |

The other seven stopped by themselves before the first checkpoint.

## Sessions that did real work

Test runs are ignored, or the gate would have been off.

| Sessions | Checkpoints | As run live | 0.6.0 | **New gate** |
|---|---:|---|---|---|
| 64 Opus benchmark sessions, every $0.25 | 86 | 3 check-ins, 0 ended | 2 check-ins, 0 ended | **2 check-ins, 0 ended** |
| 10 longer sessions from the author's machine, every $1 | 239 | 2 check-ins, 1 ended (archived) | 3 check-ins, 0 ended | **3 check-ins, 0 ended** |
| **Those 74** | 325 | 1 ended | 0 ended | **0 ended** |
| Holdout: 25 sessions of the first delegation probe | 28 | 0 | 0 | **0 check-ins, 0 ended** |

The older columns match the counts archived on 2026-12-22. The holdout was scored once the rules were in place, and no rule was
changed for it.

## What it doesn't show

- **The new rules were fitted to those three runs.** That running an unused script earns nothing, and that scripts outside the
  project count as unused, were added after a first replay ended only one of the three.
- **The churn rule never fired in a recorded session**, productive or not. Only the scripted ones and the tests exercise it. It
  ends the scripted `failing_check` one checkpoint sooner (call 28, not 42).
- **Two mistakes turned up in the longer sessions and were fixed**: a fixture and a script were called unused although new tests
  used them. Neither had changed a decision.
- The holdout has no throwaway scripts in it, so it tests false alarms only.
- Every tree was rebuilt: the live test's starting files, the repository at each benchmark task's base commit (60 of 64, and 21
  of 25 in the holdout; the rest had none and fell back to the 0.6.0 rule), and git history for the longer sessions. Files that
  a session wrote through a shell script can't be seen there.
- A replay can't show what an agent does after a check-in. That takes a live, registered test.

Files: [replay.json](replay.json).
