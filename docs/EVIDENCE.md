# Evidence

Every live test of the circuit breaker, wins and misses, plus how to run the evals. The delegation, `reckon heal` and budget-autonomy results have their own pages in [`evals/results/`](../evals/results/). For the overview, see the [README](../README.md).

## Does the breaker change outcomes? A/B tests

**v0.2: the Fresh-Eyes brief.** 40 more live headless Haiku sessions, 10 per arm on each trap, same design as the v0.1 test below. The breaker arm runs v0.2's hooks: both rules, and the brief injected on every trip. The control arm has no post-tool hooks (`python evals/ab_breaker.py --trap thrash|plateau --runs 10`; raw results in [`evals/results/`](../evals/results/), $0.59 in total):

| trap | arm | tests green | breaker fired | mean cost | mean turns | turns, SD | worst run |
|---|---|---|---|---|---|---|---|
| single-file (`--thrash`) | breaker | 10/10 | 8/10 | $0.0141 | 13.5 | 2.5 | 18 turns, $0.018 |
| | control | 10/10 | — | $0.0152 | 14.5 | 5.5 | 23 turns, $0.023 |
| multi-file (`--plateau`) | breaker | 7/10 | 1/10 | $0.0161 | 17.2 | 4.5 | 27 turns, $0.025 |
| | control | 6/10 | — | $0.0167 | 20.2 | 5.2 | 27 turns, $0.022 |

**Where the breaker fires, it trims the tail. Typical runs are unchanged.**

- **Means.** No difference in mean cost or turns on either trap (single-file: −$0.0011, p = 0.56; −1.0 turns, p = 0.64).
- **Looping runs only (single-file trap).** Breaker runs averaged 13.6 turns and $0.0142, against 16.1 turns and $0.0165 for control (p = 0.24). That is suggestive, not significant.
- **Spread.** The v0.1 test below left one lead: a narrower spread of cost with the breaker. This run tested it as a stated hypothesis, and it **replicated** on the single-file trap. The standard deviation of cost was $0.0023 against $0.0052 (Brown–Forsythe-style permutation p = 0.031), and of turns 2.5 against 5.5 (p = 0.027).
- **Overhead gone.** No breaker run called the audit tool. The brief arrives inline, so the two extra calls the v0.1 warning cost are gone.

**The plateau rule never fired live.** In 20 runs on the multi-file trap, Haiku never patched in circles. It fixed `cart.py` (1/5 to 2/5), fixed `pricing.py`, saw no change, and then *investigated* rather than re-patching. In 17 of 20 runs it found the stale bytecode and got a 5/5 run. The breaker fired once, on an identical failure, so this trap measured the hook staying out of the way, and the arms don't differ (p = 0.70 cost, 0.20 turns).

Seven runs ended red (three breaker, four control), largely because of the sandbox. Many of Haiku's compound commands (`rm … && pytest`, `( … )` groups) fell outside the sandbox's permission list and were refused. In four of the red runs it routed around the cache with `python3 -X pycache_prefix=…`, which passes 5/5 for its own run but leaves the stale file in place for a plain `pytest`. In the other three it ended without a 5/5 run.

Small samples, one model; treat the replication as the finding and the rest as leads.

**Looking for a live plateau (v0.2.1).** A trap whose answer is a hidden environment fault turned out to be the wrong test: when an edit has *no* effect, models get suspicious and investigate. A plateau needs edits that *do* change the output, just not toward green. So `demo/make-sandbox.sh --spec` is a plain hard task with no trick. An order-pricing function must reproduce a till's totals for a table of orders, and the rules have to be worked out from the cases. A held-out set of cases catches any fix that hard-codes the visible ones. Its rules are in [`evals/spec_reference.py`](../evals/spec_reference.py), which checks every case.

| trap | model | runs | green | edit → test cycles to green | plateau rule fired | cost per run |
|---|---|---|---|---|---|---|
| 4 rules, 12 cases | Haiku | 6 | 6/6 | **1** in every run | 0 | ~$0.013 |
| 7 rules, 22 cases (+10 hidden) | Haiku | 6 | 2/6 | 1–2; the work happened in scratch scripts | 0 | ~$0.04 |
| 7 rules, 22 cases (+10 hidden) | Opus | 4 | 4/4 | **1** in every run | 0 | ~$0.41 |

**Neither model patched in circles.** On the easy table, Haiku worked out all four rules from the data and fixed them in a single edit. On the hard table, it did its iterating *outside* the test suite: it wrote probe and fitting scripts that search over candidate rules, ran pytest once or twice at the end, and either found the rules or stopped and said it couldn't, without hard-coding cases. Opus worked all seven rules out before its first edit.

Across these 16 runs and the 20 of the multi-file A/B above, the plateau rule never had a plateau to catch. The live A/B the plan called for (10 Opus runs per arm on this trap, about $8) would only have measured the hook staying silent, so it wasn't run.

So the plateau rule remains proven only by the eval, the unit tests and the replays.

**Closing the blind spot, then testing where Haiku actually fails (v0.3.0).** The rule used to watch only the test runner, so a loop of edit, `python3 probe.py`, edit had no pass count it could read. Shadow runs close that gap. The first live pilot then caught a real false positive, which no replay had shown:
- Haiku's "edits" were writes to its own scratch fitting scripts outside the project, and each script run triggered a shadow run.
- `shop/orders.py` hadn't changed, so the count stayed flat, and the brief told the model to "stop patching `fit.py`".
- Now only edits inside the project count as patching.

A second pilot showed why there was still nothing to catch:
- Every edit Haiku made to the code raised the pass count.
- The red runs ended with the model *choosing* to stop, at 18/22 or 20/22.

So the remaining candidate was the stop itself. A [pre-registered](../evals/registrations/2026-12-21_red_stop.md) A/B tested holding it: 15 Haiku runs per arm on the 7-rule table, where green requires the held-out cases too (`python evals/ab_breaker.py --trap spec --runs 15 --red-stop`):

| arm | green | stops held | cost per run | turns |
|---|---|---|---|---|
| hold a red stop once | 7/15 | 9 | $0.049 | 18.1 |
| control | 6/15 | 0 | $0.071 | 19.8 |

**Holding the stop didn't help (one-sided Fisher p = 0.50).**
- **What the held runs did:** 1 of the 9 went on to green. In the other 8 the model looked again, and two raised their count, but each then said plainly that no rule it could find fits without hard-coding, and stopped.
- **What that means:** on this task Haiku isn't stuck or quitting early. It has reached the limit of what it can work out, and a nudge doesn't add ability (Opus solves the same table in one edit).
- **No harm either:** no held run hard-coded cases (one control run did), and cost was not significantly different (p = 0.23).
- The plateau rule and shadow runs fired 0 times in these 30 runs.

**Where that leaves the main claim.** Across 118 live runs on five traps since v0.2 (every result file in [`evals/results/`](../evals/results/), both arms), Claude models have not produced a patching plateau: the hook and the offline ledger both find none, apart from the two false trips that led to the inside-the-project fix. Where they fail, they either find an environment fault by investigating (the stale-bytecode traps) or hit the limit of the task (the hard table). Neither is a loop the hook can break. The plateau rule stays on, because it costs nothing until it fires and has 0 false positives on real history. But "recovers from plateaus" is not a measured claim, and the README doesn't make it.

**Looking for plateaus where they'd occur naturally.** A [pre-registered protocol](../evals/registrations/2026-12-21_recovery_protocol.md) lets an A/B run only on a setting where at least 40% of control runs plateau. Two gates of 20 SWE-bench Verified tasks each (hard ones, then more hard ones plus multi-file fixes) ran on Haiku 5.5 and Opus 5.6 without reckon: **0 plateaus in 80 runs**, and every run went green, with no edited tests and no caps reached (four were regraded from patches rebuilt from their transcripts after a grader fault). One run came close: Haiku was stuck at 1 of 2 selected tests for three edits, with a new error each time, then fixed it unaided. The plateau rule stays quiet there, but the identical-failure breaker would have fired. On local history, [`evals/plateau_miner.py`](../evals/plateau_miner.py), a looser check than the plateau rule, found no natural plateau either; the one session that reached the bar was the one running the planted traps. About a third of the gates' test commands left no summary to read, so a plateau there would be missed. The gate failed twice, so the A/B didn't run: whether the brief helps a stuck agent recover is still unproven.

Raw results: [`evals/results/`](../evals/results/) (the `v0.2.1_spec*` files; the 4-rule run used an earlier version of the table).

**v0.1: the warning alone.** 40 live headless Haiku sessions in fresh `--thrash` sandboxes, all with the same prompt and tool permissions, alternating between two arms that differ only in whether the breaker's hooks are installed (`python evals/ab_breaker.py --model haiku --runs 20`; raw results in [`evals/results/`](../evals/results/ab_haiku_2026-12-21.jsonl), $0.60 in total):

| arm | tests green | looped | breaker fired | mean cost | median cost | mean turns | worst run |
|---|---|---|---|---|---|---|---|
| breaker | 20/20 | 17/20 | 17/20 | $0.0152 | $0.0149 | 14.4 | 21 turns, $0.021 |
| control | 20/20 | 15/20 | — | $0.0151 | $0.0144 | 14.7 | 27 turns, $0.026 |

**On this task, the breaker did not change outcomes.** Every run fixed the bug either way. Mean cost and turns are the same: +$0.0001 (permutation p = 0.95) and −0.3 turns (p = 0.87). Loops were slightly shorter with the breaker (3.5 versus 4.0 identical failures per looping run, up to 6 versus 8), but not significantly (p = 0.30). Obeying it also costs about two calls (loading the tool, then running the audit), which cancels the saving. Haiku, unaided, usually notices the stale bytecode itself within a few runs, so the warning arrives about when the model would have changed course anyway.

One difference shows up: costs were less spread out with the breaker (standard deviation $0.0027 versus $0.0049; Brown–Forsythe-style permutation p = 0.004). The breaker cut off the long tail rather than the average. That test was chosen after seeing the data, so treat it as a lead for the next experiment, not a finding. It's one model, one trap, 20 runs per arm.

The A/B also exposed a missed loop. The costliest control run re-ran just the failing test (`pytest …::test_add`), and ran `pytest --co` and a probe test in another folder. The smaller failing set looked like a new error, and the commands that ran no tests counted as fixes, so reckon saw no loop. Now a run that selects tests (`::name`, `-k`, `--lf`) matches the full run it narrows down, and a test command that passes resolves a failure only if it actually ran the tests.

## Run the tests and the eval

```bash
pytest
```

```bash
python evals/loop_detection_eval.py
```

```bash
python evals/budget_autonomy_eval.py
```

The first eval has no network access and is deterministic. It runs ten synthetic sessions written in the real transcript schema. Five are the original patterns: two clean, and three that thrash (failing-Bash retries, re-reads of the same slice, edit then rollback). Three reproduce what live dogfooding found: failures hidden by `| tail`, three runs the user asked for (must not count as waste), and an agent carrying on past those three (must still be caught). Two cover v0.2's plateau rule: a two-file patching plateau whose every run fails differently (caught at the third flat cycle) and the same shape with a climbing pass count (must stay silent). CI runs the tests, both scripted evals (10 and 14 sessions) and an MCP smoke test on every push, on Python 3.11 to 3.13. For each session it asserts which calls are waste, the exact call where the breaker fires, and the dollars saved. It exits non-zero on any failure. Every synthetic turn costs the same $0.07004, so every dollar figure is a call count times that cost:

```
session                 calls    total    waste   eff  trip  hook    saved
clean_feature               5   0.4202   0.0000  100%     -     -   0.0000
clean_recovered             4   0.3502   0.0000  100%     -     -   0.0000
bash_retry_loop            10   0.7704   0.3502   55%     5     5   0.1401
repeated_reads             10   0.7704   0.2101   73%     3     -   0.0700
edit_rollback               8   0.6304   0.2802   56%     3     -   0.1401
piped_test_loop             3   0.2802   0.2101   25%     2     2   0.0000
requested_repeats           3   0.2802   0.0000  100%     -     -   0.0000
requested_then_thrash       6   0.4903   0.2101   57%     5     5   0.0000
patching_plateau            8   0.6304   0.4202   33%     7     7   0.0000
plateau_progress           10   0.7704   0.0000  100%     -     -   0.0000
```

`trip` is where the ledger's breaker fires; `hook` is where the live hook fired when the session was replayed through it with the transcript growing call by call. The hook watches failures, plateaus and loop spend. Read loops and rollbacks are caught by `audit_agent_trajectory`, not by the hook. Because the sessions are synthetic, this eval shows the detector does what it claims on known patterns. It says nothing about how often real sessions loop.

To watch the circuit breaker, audit and receipt in a throwaway project, see [demo/README.md](../demo/README.md).

To check the server by hand:

```bash
npx @modelcontextprotocol/inspector .venv/bin/reckon-mcp
```
