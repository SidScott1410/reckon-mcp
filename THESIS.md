# Why Autonomous Agents Need Economic Proprioception

*Research PM memo · Sidney Scott, Reckon Research · December 2026 · updated for v0.7*

*The full argument is in [The Oversight Tax](papers/01-the-oversight-tax-positioning.md), and the full evidence in [The Meter and the Brake](papers/02-reckon-methodology-and-results.md).*

**In short.** An agent you have to watch is not autonomous. The sign of a stuck coding agent is not the size of the bill but its shape: the same failure again, or edit after edit that passes no new test. Both are visible in the trace while they happen. reckon-mcp acts on that in four places:

- **Inside the session.** It interrupts the loop with facts the agent stopped looking at: the failing assertion, the diff, which interpreter runs, stale bytecode, read fresh from disk.
- **Across sessions.** `reckon heal` turns a repo's recurring traps into `CLAUDE.md` rules, so the same mistake costs once.
- **Across models.** `stretch_delegate` hands bounded work to Haiku or Sonnet, checks it with the user's own command, and prints what was saved after counting the main session's own handover and review.
- **Without supervision.** An opt-in budget asks, at each checkpoint, whether the last stretch left anything behind. Replayed over recorded sessions it ends 3 of 3 runaways and none of 99 others. A registered live trial is the next milestone, and it stays opt-in until then.

The measurements, with their conditions, are under "What reckon-mcp tests" below. In brief:

- **Few false alarms:** one alert in 8 real sessions, and one in 80 SWE-bench runs that all succeeded.
- **A tighter tail where the breaker fires.** The spread of turns halves in a live A/B, replicating an earlier one.
- **Typical runs are left alone.** The breaker is insurance against the bad session; it doesn't shorten the ordinary one.
- **Cheaper workers.** Sent straight to them, 30 of 30 SWE-bench tasks were solved for $1.82, against $17.13 on Opus alone. When Opus decides for itself it delegates 14 of 15 bounded tasks and saves 14% to 22%, because its own side is now most of the cost. Part of that is a fixed startup cost, covered under "The boot floor" below.
- **A gate that catches most risky diffs.** On a blind set, written by the gate's author before its code existed, it flagged 23 of 28 risky changes and none of 28 ordinary ones. It uses fixed rules and no model. What spans several functions, or only shows when the code runs, still needs a person.
- **Useful memory.** With the right guardrails in `CLAUDE.md`, a solved task cost half as much on one small repo ($0.0053 against $0.0108, p < 0.0001). Completion didn't change.
- **Current models investigate rather than plateau.** In 118 live runs on five traps, no Claude model patched in circles. They either found the fault by investigating, or reached the limit of the task and said so. Holding a red stop for one more look didn't change that (pre-registered A/B, 7/15 vs 6/15).

## The problem

AI is the first trillion-dollar infrastructure that cannot yet state, in a standard unit, what its output costs. [The Missing Meter](https://themissingmeter.org) names the unit that is missing: the **served token**, one output token delivered inside its latency target and above a declared quality floor. Dollars per GPU-hour price the machine. Tokens per second measure activity. Neither measures work that counted.

Autonomous agents make the gap worse. A chat model spends one response at a time, and a person reads each one. A coding agent spends dozens of responses per task, and nobody reads the middle ones. When an agent thrashes (re-running a failing command, re-reading a file it has not changed, undoing its own edit), every one of those calls is billed at the same rate as the call that fixed the bug. The invoice cannot tell them apart. Neither can the agent.

## The claim

An agent that cannot sense its own spend cannot bound it. Humans get this sense for free: you notice the third time you retype the same command. Agents need it built: a running, outcome-classified account of what they have spent and whether it produced anything. That is economic proprioception. It turns the served-token rule from an accounting convention into a control signal.

Three properties make it useful rather than decorative:

1. **Outcome-classified, not volume-counted.** Token totals already exist; ccusage and Claude Code's own `/cost` report them. What they do not report is which dollars bought work. The split is the product. Prompt caching sharpens this: by mid-session most input tokens are cache reads, billed at a tenth to a twentieth of the input rate on current Claude list prices, so token share and dollar share diverge, and only dollars matter.
2. **In the loop, not after it.** A report read the next morning is a post-mortem. The same signal at the third identical failure is a circuit breaker. Claude Code hooks put it there: a `PostToolUse` hook can send text straight back to the model next to the tool result.
3. **Honest about what it knows.** A meter that guesses is worse than none. Prices here carry a source URL and read time. An unknown model is reported as unpriced, never estimated. Self-host costs are labelled as roofline predictions, not measurements.

## What this changes in agentic UX

- **Cost-bounded autonomy.** "Work on this until it is done" becomes "work on this while spend keeps buying verified progress". The bound is on unverified spend (dollars since the last passing test or resolved error), not on total spend. A long, productive session should never trip it; a short thrash should.
- **Interruption with a reason.** A breaker that stops the agent must say why and what to do next. Here it names the loop, its dollar cost, and one recovery step (read the error once, form one hypothesis, change approach), and it tells the user at the same moment.
- **Routing as a consequence, not a setting.** Once spend is visible per task, "should this subtask run on a smaller model, or on self-hosted silicon?" becomes a question with a priced answer. The answer can be no. If the cheaper path cannot meet the latency target, its cost per served token is undefined rather than low.

## One runtime, two tiers

![Two-tier architecture: reckon-mcp informs the agent from inside the loop, and reckon-proxy refuses calls on the wire](assets/two-tier.svg)

A sense of spend works by informing the model. That covers an agent that is lost. An agent that is wrong, hijacked, or one of twelve sharing a wallet needs a limit that holds without its cooperation, and that is the second tier: [reckon-proxy](https://github.com/SidScott1410/reckon-proxy), which checks each call on the wire and refuses the ones that break a rule. Tier 1 explains why the agent is stuck and what to try next. Tier 2 holds the limit. [Its thesis](https://github.com/SidScott1410/reckon-proxy/blob/main/THESIS.md) makes the case for the transport.

## The boot floor

On the 11 small tasks a worker solved in our second delegation probe, Opus's side cost 65% of what Opus alone would have. We set out to get that under 30% with a shorter handover. [Replaying the recordings offline](evals/results/handover_replay_2026-12-23/README.md) showed why that can't work on tasks this small: 36% of the solo cost, about $0.14 a session, is Claude Code loading its own prompt. It's paid before any work starts, whether Opus delegates or not.

So there are two numbers, and they answer different questions:

| Opus's share of the solo cost | Recorded | Projected with v0.6 |
|---|---|---|
| **Total**, a fresh session per small task | 65% | 46%: 36% startup and 10% oversight |
| **Incremental**, startup left out on both sides | 45% | **15%** |

The incremental number is the one a design can change. v0.6 goes after it by moving the handover from the model to the server. Opus writes one sentence. The signatures, docstrings, imported symbols and failing assertions are read from disk by fixed rules, which is 86% less for Opus to write. Tests that failed before the work no longer count against the worker, and what comes back is 31% shorter.

In a session that's already open, the startup is paid for, so the incremental number is what delegating the next task costs. On a larger task the startup shrinks as a share. Both should come in under 30%. That is a projection: the replay assumes Opus delegates in one sentence and closes in one reply. A live, registered run has to confirm it.

The lesson for agent economics is general. **A fixed cost per session sets a floor under every small task**, and no amount of cleverness in the handover gets below it. The way down is to share the session, or to hand over bigger pieces.

## What reckon-mcp tests, and what comes next

The prototype joins three primitives: agent-cost's outcome classification, tokenprice's provenance-tracked prices, and berth's placement priors. It exposes them to Claude Code as one MCP server plus two hooks. Its regression eval is synthetic: ten scripted sessions with known loops (two of them v0.2's patching plateau and its no-loop control), asserting the exact call where the breaker fires and the loop spend it would have prevented. Three of them reproduce failures found by running it in a real Claude Code session, including a false positive: three runs the user explicitly asked for, which the breaker had called waste. On the author's machine, the ledger's total for one real 583-turn session came within 4% of the figure Claude Code recorded for the same session. That is one session: a sanity check, with validation across many still to come.

Two empirical checks go beyond the synthetic eval. **Precision:** replayed over the author's 8 real Claude Code sessions still on disk (2,188 tool calls, $171.06 at v0.3.1), the breaker fires once, on tests that had failed three runs in a row and were fixed on the next. It would also have fired in one of 80 SWE-bench runs that all succeeded. The plateau rule fires in none of them. (An earlier sweep of 18 sessions at v0.2.1 raised no flags, but replayed only the start of long outputs.) **Recovery:** in a sandbox with a planted stale-bytecode trap (a `__pycache__` file that silently ignores every source edit), live Opus and Haiku sessions each repeated the same failing test run, the breaker fired at the third identical failure, and each model called the audit, found the `.pyc` and got the tests green: Opus in 11 turns for $0.37 (89% efficiency), Haiku in 12 turns for about $0.01. Each check has a defined reach. One developer's history shows that the rules seldom cry wolf; the base rate of loops needs many developers (question 1 below). One recovery per model shows the mechanism works end to end; whether the warning *causes* the recovery is what the A/B tests in question 3 measure.

Open questions, in priority order:

1. **Base rates.** How often do real agent sessions loop, and what share of spend is loop waste? Unknown. Answering it needs opt-in transcripts from many users, not one machine.
2. **False trips.** Some retries are legitimate: flaky tests, network waits, a long build. The cost of a false stop is user trust. The threshold (three failures or $1.50) is a starting point, not a measured optimum.
3. **Does the warning change behaviour?** Partly answered.
   - **First A/B (v0.1).** 40 live Haiku sessions on the stale-bytecode trap, 20 with the breaker and 20 without. No difference in outcome, mean cost or turns: every run recovered either way, because Haiku tends to find the bug on its own a few runs later. The one difference was a narrower spread of cost with the breaker (p = 0.004), but that test was chosen after seeing the data.
   - **Second A/B (v0.2, the warning replaced by the inline Fresh-Eyes brief).** It tested the spread as a stated hypothesis, and it replicated: on the same trap the spread of turns fell from 5.5 to 2.5 (p = 0.027) and of cost by more than half (p = 0.031). Means again did not differ.
   - **The plateau trap.** On a multi-file trap built to provoke patching plateaus, Haiku investigated instead of patching in circles, and the plateau rule never fired in 20 runs.
   - **A spec-inference trap (v0.2.1).** A plain hard task: work out seven interacting pricing rules from a table of cases. Opus solved it in one edit in all 4 runs. Haiku iterated in its own scratch scripts rather than through the test runner, so the rule had nothing to count.
   - **Seeing past the test runner.** Shadow runs now let the hook count progress when the agent checks its work with its own scripts. On the spec trap they found nothing: Haiku's iterating happened in scratch scripts outside the project, and each of its edits to the code raised the pass count.
   - **Holding a red stop.** The red runs ended with the model choosing to stop. A pre-registered A/B held that stop once, with every failing case laid out: 7/15 green against 6/15 (p = 0.50). The held runs looked again, then said, correctly, that they couldn't find the rule. That is a capability limit, not a loop.
   - **So far:** the breaker cuts off long identical-failure loops and leaves typical runs alone. Whether current models plateau at all is the open question; in these settings they don't. The next test needs a setting where they do, perhaps long real tasks rather than traps, before any intervention can be measured against it.
4. **Verified progress beyond tests.** "A test passed" is a strong signal, but many tasks have no tests. A general notion of verified progress is the hard part of the served-token idea applied to agents.
   - **A first attempt, off by default.** `RECKON_AUTONOMY_BUDGET_USD` gives an unattended session a budget. At each checkpoint the hook counts what the last stretch left in the project: new lines that survived, new files and functions, fewer linter or type findings. New code counts only once something in the project leads to it, by an import, a call or an entry point. A stretch that left nothing earns a question. Two in a row earn a warning, or end the session if over half of their cost was churn.
   - **What it can't see.** It measures that something new exists and is used, not that it is right or wanted. It also can't tell research from a dead end.
   - **Evidence so far.** Fourteen scripted sessions, written by the rule's author. Replayed over 64 recorded Opus benchmark sessions with test runs ignored, it would have questioned 2 and ended none. The [first live test](evals/results/budget_autonomy_2026-12-22/README.md) stopped as "not testable" after 10 of 20 runs: on tasks that can't be done, Opus mostly said so for $0.10 to $0.27. The two gated runs that kept spending were missed, because every throwaway script counted as progress. The scoring now follows what the project uses. [Replayed](evals/results/reachability_replay_2026-12-23/README.md), it ends those two and a third, and none of 74 productive sessions. It was shaped by those runs, so it needs a new live test.

The bet underneath all of it is the Missing Meter's: whoever meters the work defines the business. Agents will be bought by the outcome, and the outcome has to be measured in a unit both sides can check.
