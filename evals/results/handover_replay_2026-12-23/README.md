# Offline replay of the second probe's hand-overs, 2026-12-23

No model was called: $0.00. [`replay_handover.py`](../../replay_handover.py) rebuilt the checkouts of the 14 tasks that Opus
delegated in the [second probe](../delegation_probe2_2026-12-22/README.md), ran each recorded check before and after applying the
patch the worker really made, and packed the prompt that 0.6.0 would send from one sentence.

## What it measured

| | Second probe | 0.6.0, replayed |
|---|---|---|
| Task text Opus writes, 14 tasks | 14,400 characters | **567** (96% fewer) |
| Whole tool call Opus writes | 17,255 characters | **2,382** (86% fewer) |
| Packet the worker gets, built by the server | none | 6,157 characters on average, 10,553 at most |
| Packets with the failing test's source | | **14 of 14** |
| Correct patches refused because of tests that already failed | 2 | **0** |
| Patch text that comes back | 20,676 characters | 14,187 (31% fewer), every changed line kept |

- Those 2 are sympy-13647 and sympy-14531. The third hand-back, sympy-13798, was a worker that stopped to ask. Its patch would
  have passed too, but the server only runs the check on finished work.
- Of the 19 source files the maintainers changed, the packets point to 13 when they use the files Opus named, and to 10 with
  none named.
- Two Django checks crash before they list their failures. They fall back to the old rule: the check has to pass outright.

## Where Opus's side of the cost goes

The 11 tasks a worker solved, against $4.36 for Opus alone:

| | Cost | Share of Opus alone |
|---|---|---|
| Loading Claude Code's own prompt, once per session | $1.58 | **36%** |
| Writing the hand-over | $0.13 | 3% |
| Everything after the worker: diff, re-run tests, rewrites | $1.13 | 26% |
| All, as recorded | $2.84 | 65% |
| *Projected: one closing reply after the worker* | *$2.01* | *46%* |

**On tasks this small, each in a session of its own, 30% can't be reached by a cheaper hand-over.** The prompt load alone is
36%, and Opus alone pays it too. Leave it out on both sides, as for a second task in an open session, and Opus's share goes
from 45% as recorded to a projected 15%.

The projections assume that Opus does as it's told: one sentence, one look at the diff, one closing reply of 450 tokens. No run has
tested that yet, nor whether workers do as well with a packet as with Opus's own text. That takes a paid, registered run.

`replay.json` has the numbers per task.
