# Live plateau test (Stage 2), 2026-12-22: stopped at calibration

[Registered protocol](../../registrations/2026-12-22_plateau_live.md). The A/B would only run if at least 2 of 5 control
sessions plateaued: three edit-and-test cycles with no new test passing.

**None did, so the A/B wasn't run.** That is this stage's result.

| | Plateaued | Solved, held-out cases included | Blocked by our setup | Cost |
|---|---|---|---|---|
| Calibration 1 (the gate) | **0/5** | 5/5 | 0/5 | $0.043 |
| Calibration 2 (a repeat, corrected setup) | 0/5 | 5/5 | 0/5 | $0.049 |

- **Calibration 1 decides.** It ran on the old permission list, but the fault didn't touch it: every session ran the suite.
- **Calibration 2 is only a check** that the setup didn't cause the first result. It was registered, before it ran, as
  unable to open the A/B ([amendment 3](../../registrations/2026-12-22_plateau_live.md)).

All 10 sessions did the same thing: ran the tests once, made their edits to the three files, ran the tests again and
passed. Haiku worked out three interacting bugs before testing, so there was no chain of failed patches for the breaker
to interrupt.

**So "the breaker helps a session out of a plateau" is still untested**, because we still can't make one happen.

Files: [calibration_1.jsonl](calibration_1.jsonl) (locked code at commit `27d6719`) and
[calibration_2.jsonl](calibration_2.jsonl) (`189f8b7`).
