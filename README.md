<p align="center"><img src="https://raw.githubusercontent.com/SidScott1410/reckon-mcp/main/assets/hero.svg" alt="reckon-mcp: economic proprioception for autonomous coding agents. Know the spend. Break the loop. Delegate the work. Remember the lesson." width="100%"></p>

<p align="center">
<a href="https://github.com/SidScott1410/reckon-mcp/actions/workflows/ci.yml"><img src="https://github.com/SidScott1410/reckon-mcp/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
<a href="https://github.com/SidScott1410/reckon-mcp/releases/latest"><img src="https://img.shields.io/github/v/release/SidScott1410/reckon-mcp?color=257de0" alt="Latest release"></a>
<img src="https://img.shields.io/badge/python-3.11%20to%203.13-257de0" alt="Python 3.11 to 3.13">
<a href="https://github.com/SidScott1410/reckon-mcp/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-257de0" alt="Apache 2.0"></a>
</p>

<p align="center"><a href="#install">Install</a> · <a href="#one-runtime-two-tiers">Two tiers</a> · <a href="#the-evidence">Evidence</a> · <a href="#what-we-assumed-and-what-reality-proved">Discoveries</a> · <a href="#where-this-is-going">Roadmap</a> · <a href="https://github.com/SidScott1410/reckon-mcp/blob/main/THESIS.md">Thesis</a> · <a href="https://github.com/SidScott1410/reckon-mcp/blob/main/papers/README.md">Papers</a> · <a href="https://github.com/SidScott1410/reckon-mcp/blob/main/docs/HOW-IT-WORKS.md">How it works</a></p>

**Your coding agent has no idea when it's wasting your money. reckon-mcp gives it that sense.**

It's an open-source runtime for closed-loop economic proprioception, and to our knowledge the first to join cost accounting, loop breaking, repo memory and verified delegation to cheaper models in one loop that acts while the agent is still working.

![Benchmark card: 89.4% lower cost with bounded delegation, 51.5% lower cost per solved task with reckon heal, 23 of 28 risky changes caught with no false alarms, 3 of 3 runaway sessions ended in offline replay](https://raw.githubusercontent.com/SidScott1410/reckon-mcp/main/assets/benchmark-card.svg)

## The thesis

**An agent that can't sense its own spend can't bound it.** You notice the third time you retype the same failing command. An agent doesn't. Each retry is billed at the same rate as the call that fixes the bug, and nothing in its context tells the two apart.

Humans have proprioception: a constant sense of where the body is and what it's doing. reckon-mcp builds the economic version for agents, a running account of what was spent and whether it bought anything, and feeds it back mid-session. The goal is an agent you can leave alone with a budget. [Read the full thesis](https://github.com/SidScott1410/reckon-mcp/blob/main/THESIS.md).

| The agent should know | reckon-mcp gives it |
|---|---|
| 💸 **What it has spent** | Every call priced from Claude Code's own transcript, and split into useful work and loop waste |
| 🛑 **When it's stuck** | A circuit breaker at the third identical failure, with the failing assertion, the changes and the real environment read fresh from disk |
| ⚡ **Who should do the work** | `stretch_delegate`: bounded tasks go to Haiku or Sonnet, checked by your own command, with a receipt for the net saving |
| 🧠 **What went wrong before** | `reckon heal` mines past sessions and writes the recurring traps into `CLAUDE.md` |
| 🧭 **Whether to keep going** | An opt-in budget for unattended work with no tests: is the money still buying progress? |

## One runtime, two tiers

![Two-tier architecture. Tier 1, reckon-mcp, watches every tool call inside a Claude Code session and answers with a brief or a stop. Tier 2, reckon-proxy, stands between any agent and its MCP servers and model APIs, and refuses the calls that break a rule](https://raw.githubusercontent.com/SidScott1410/reckon-mcp/main/assets/two-tier.svg)

An agent needs a signal it can use and a limit it can't argue with. reckon-mcp is the signal. [reckon-proxy](https://github.com/SidScott1410/reckon-proxy) is the limit. Each runs on its own, and they work together.

| | **Tier 1: reckon-mcp** | **Tier 2: [reckon-proxy](https://github.com/SidScott1410/reckon-proxy)** |
|---|---|---|
| **Where it acts** | in the loop, inside a Claude Code session | on the wire, in front of any MCP client or model API |
| **How it acts** | informs the agent, briefs it, delegates for it | refuses the call before it leaves |
| **Cost** | **89.4% lower** on bounded work sent straight to cheaper models: $1.82 against $17.13, 30 of 30 solved by both | **$0.994 of a $1.00 cap** spent by 12 racing processes, never over in 20 races |
| **Speed** | **8.1 turns against 15.0** with repo memory, and **51.5% lower cost** per solved task (30 sessions, one repo, p < 0.0001) | **0.05 ms** per atomic SQLite WAL charge, median of 2,000 |
| **Safety** | **23 of 28** risky changes caught on a blind set, **0 of 28** false alarms | **125 of 125** rule-breaking calls refused, **0** reached the server |
| **Runaways** | **3 of 3** testless runaway sessions ended by call-graph reachability, **0 of 99** others (offline replay) | identical failures warned about at the third and, with `--on-loop block`, refused at the fourth |
| **Hardening** | **924** tests | **571** tests, **82,500** fuzz cases with 0 crashes, 69 of 69 deliberate regressions caught |
| **Release** | v0.7.0, [`reckon-runtime`](https://pypi.org/project/reckon-runtime/) on PyPI | v0.5.0, [`reckon-proxy`](https://pypi.org/project/reckon-proxy/) on PyPI |

Tier 2 is measured on local mocks. [Conditions for tier 1](#the-evidence) and [for tier 2](https://github.com/SidScott1410/reckon-proxy/blob/main/README.md#the-evidence).

**Two papers set out the case and the evidence.** [The Oversight Tax](https://github.com/SidScott1410/reckon-mcp/blob/main/papers/01-the-oversight-tax-positioning.md) measures what it costs to supervise an agent and commits to five dated predictions. [Reckon: Methodology and Results](https://github.com/SidScott1410/reckon-mcp/blob/main/papers/02-reckon-methodology-and-results.md) specifies both tiers, reports 442 live runs and every replay, and shows how to reproduce the numbers for $0.00.

## See it work

![Replay: three failing runs trip the breaker, Claude gets a brief with both failing assertions, the audit names the loop, the fix lands and the tests pass](https://raw.githubusercontent.com/SidScott1410/reckon-mcp/main/assets/demo.gif)

<sub>A replay in the demo sandbox. The tests, edits, hook and audit are real. The agent's turns are scripted at a fixed $0.07 each. [Watch a live, unscripted recovery](https://github.com/SidScott1410/reckon-mcp/blob/main/docs/HOW-IT-WORKS.md#how-spend-is-classified), or [run it yourself](https://github.com/SidScott1410/reckon-mcp/blob/main/demo/README.md).</sub>

## Architecture

![Hooks watch every tool call and can send a brief or stop the session. The MCP server carries the delegation rule and the tools. Bounded Haiku or Sonnet workers pass your verify command and a security diff scan before results go back.](https://raw.githubusercontent.com/SidScott1410/reckon-mcp/main/assets/architecture.svg)

One local MCP server and one hook command. The analysis runs on your machine, from transcripts Claude Code already writes. [How each part works](https://github.com/SidScott1410/reckon-mcp/blob/main/docs/HOW-IT-WORKS.md).

## The evidence

![Individual runs: the Stretcher was cheaper than Opus alone on all 30 tasks; with reckon heal the dearest session cost less than the cheapest one without it; with the breaker, sessions took 10 to 18 turns against 8 to 23](https://raw.githubusercontent.com/SidScott1410/reckon-mcp/main/assets/evidence.svg)

| What we tested | Result | Conditions |
|---|---|---|
| [Bounded delegation](https://github.com/SidScott1410/reckon-mcp/blob/main/evals/results/stretcher_ab_2026-12-22/README.md) | **$1.82 against $17.13**, 30 of 30 solved by both, 6.4× less agent time | 30 SWE-bench Verified tasks, sent straight to the workers. Parity is shown on these 30 tasks, not for every kind of work |
| [Autonomous delegation](https://github.com/SidScott1410/reckon-mcp/blob/main/evals/results/delegation_probe2_2026-12-22/README.md) | Opus delegated **14 of 15** bounded tasks and kept **6 of 6** sensitive or unclear ones. **14–22% net saving** | 38 headless runs, with Opus's own handover and review counted |
| [Security gate](https://github.com/SidScott1410/reckon-mcp/blob/main/docs/HOW-IT-WORKS.md#the-security-gate) | **23 of 28 risky changes caught (82%), 0 of 28 false alarms** | A blind set, written by the gate's author in a separate session before the gate's code existed, and scored once. The scan in v0.5.0 caught 2 of those 28 |
| [One-sentence handover](https://github.com/SidScott1410/reckon-mcp/blob/main/evals/results/handover_replay_2026-12-23/README.md) | Opus writes **86% less** (2,382 characters against 17,255) and gets back **31% less** diff text. False hand-backs from tests that already failed: **2 before, 0 now** | 14 recorded delegations, replayed offline for $0.00 |
| [`reckon heal`](https://github.com/SidScott1410/reckon-mcp/blob/main/evals/results/heal_ab_rerun_2026-12-22/README.md) | **51.5% lower cost per solved task**, 8.1 turns against 15.0 (p < 0.0001) | 30 Haiku sessions, one small repo with two known traps. 15 of 15 solved either way |
| [Circuit breaker](https://github.com/SidScott1410/reckon-mcp/blob/main/docs/EVIDENCE.md#does-the-breaker-change-outcomes-ab-tests) | **Over 50% less spread** in cost (p = 0.031) and turns (p = 0.027). No significant change in the averages | 20 Haiku sessions on a planted loop |
| [Quiet on real work](https://github.com/SidScott1410/reckon-mcp/blob/main/docs/HOW-IT-WORKS.md#how-spend-is-classified) | **1 alert in 2,188** tool calls, on tests that had failed three times running | 8 real sessions from one developer |
| [Net-savings receipts](https://github.com/SidScott1410/reckon-mcp/blob/main/docs/HOW-IT-WORKS.md#stretch-delegate-bounded-work-to-a-cheaper-model) | **$0.88 reported, $1.15 real** | 14 autonomous delegations, replayed |
| [Budget autonomy with the reachability gate](https://github.com/SidScott1410/reckon-mcp/blob/main/evals/results/reachability_replay_2026-12-23/README.md) | **3 of 3 runaway sessions ended**, with 28% of their cost unspent (v0.6.0: 1 of 3, 2%). False terminations: **0 of 74** productive sessions and **0 of 25** in a holdout | Recorded sessions, replayed offline for $0.00. The gate was tuned on the 3 and the 74, not on the 25. Opt-in until a registered live trial follows the [first, inconclusive one](https://github.com/SidScott1410/reckon-mcp/blob/main/evals/results/budget_autonomy_2026-12-22/README.md) |

The delegation, `heal` and budget tests were [registered in advance](https://github.com/SidScott1410/reckon-mcp/tree/main/evals/registrations/), with code hashes locked before the first paid run. The raw logs of all 442 live runs are in the repo, so [recomputing them costs $0.00](https://github.com/SidScott1410/reckon-mcp/blob/main/docs/EVIDENCE.md#run-the-tests-and-the-eval). The misses are published next to the wins.

> **Before you delegate sensitive code:** `solved` means your check passed, not that the change is safe. The security gate caught 23 of 28 risky changes in its latest blind test, and 28 of 40 in the one before. It reads code and never runs it, so mistakes that span several functions or only show at runtime still need a person to review the diff. [Every score](https://github.com/SidScott1410/reckon-mcp/blob/main/docs/HOW-IT-WORKS.md#the-security-gate).

## What we assumed, and what reality proved

| We expected | We found | So |
|---|---|---|
| Hard tasks need the big model | Haiku or Sonnet finished 29 of 30 tasks, including 7 of the 8 in the hard group | the cheap model goes first, and Opus is the backstop |
| Give Opus a cheaper worker and it will use it | it delegated 0 of 10, then [1 of 10](https://github.com/SidScott1410/reckon-mcp/blob/main/evals/results/delegation_probe_2026-12-22/README.md) once it could see the whole tool. With a firm rule in the server's instructions: [14 of 15](https://github.com/SidScott1410/reckon-mcp/blob/main/evals/results/delegation_probe2_2026-12-22/README.md) | a tool in view isn't a decision to use it. New wording in a new place worked; the test changed both at once, so it doesn't separate them. What's left of the cost is the handover, not the worker |
| Opus's side of a delegation is mostly handover, so a shorter one gets it under 30% | [the replay](https://github.com/SidScott1410/reckon-mcp/blob/main/evals/results/handover_replay_2026-12-23/README.md) found a floor: loading Claude Code's own prompt costs about $0.14 per session, **36%** of what Opus alone spends on a small task. Opus pays it either way. Leave it out on both sides and Opus's share goes from **45% to a projected 15%** | in a fresh session on a small task the total stays near **46%** (36% startup, 10% oversight). In a session that's already open, the startup is paid for and 15% is the figure that counts |
| Stuck agents patch in circles | none did in 198 live runs: [118 on five traps](https://github.com/SidScott1410/reckon-mcp/blob/main/evals/results/plateau_live_2026-12-22/README.md) and [80 on SWE-bench](https://github.com/SidScott1410/reckon-mcp/blob/main/evals/registrations/2026-12-21_recovery_protocol.md). The loops we saw were the same failure repeating | the breaker focuses on repeats, and the search for a live plateau goes on |
| Guardrails from `reckon heal` help new sessions finish | they finish for [half the cost](https://github.com/SidScott1410/reckon-mcp/blob/main/evals/results/heal_ab_rerun_2026-12-22/README.md), not more often: $0.0053 against $0.0108 per solved task (p < 0.0001), 15 of 15 solved either way. One small repo, with history written to contain its traps. The [first try](https://github.com/SidScott1410/reckon-mcp/blob/main/evals/results/heal_ab_2026-12-22/README.md) failed its registered test, and its 15 against 8 in completion came from our own permission list | right rules pay off; next is how often real history yields them |
| A warning makes every run shorter | typical runs didn't change; the spread between runs more than halved | this is insurance against the bad session |
| With no tests, new lines of code show progress | on impossible tasks, the runs that kept spending [wrote script after script](https://github.com/SidScott1410/reckon-mcp/blob/main/evals/results/budget_autonomy_2026-12-22/README.md) that nothing else used, and each line counted as progress | new code now scores only once the project uses it, by an import, a call or an entry point. [Replayed](https://github.com/SidScott1410/reckon-mcp/blob/main/evals/results/reachability_replay_2026-12-23/README.md), that ends all 3 runaway sessions and none of 99 others |

## Install

Python 3.11 or newer. With [uv](https://docs.astral.sh/uv/), in one line:

```bash
uv tool install reckon-runtime
```

Or with pip, into a venv of its own:

```bash
python3 -m venv ~/.venvs/reckon-mcp
~/.venvs/reckon-mcp/bin/pip install reckon-runtime
```

For the latest from GitHub, use `git+https://github.com/SidScott1410/reckon-mcp.git` in place of `reckon-runtime`.

> **The PyPI package is `reckon-runtime`, not `reckon-mcp`.** That name is held by an unrelated project. The commands are still `reckon`, `reckon-hook` and `reckon-mcp`.

Prices come from a built-in snapshot. For the optional live price feed, add [tokenprice](https://github.com/SidScott1410/tokenprice) to the same venv:

```bash
~/.venvs/reckon-mcp/bin/pip install git+https://github.com/SidScott1410/tokenprice.git
```

For development (tests, eval, demo), clone it instead:

```bash
git clone https://github.com/SidScott1410/reckon-mcp && cd reckon-mcp
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
```

It needs `mcp` 2.4 or newer, the first release that can serve skills. That support is still marked beta in the SDK.

## Wire it into Claude Code

Use absolute paths to the venv's scripts. Hooks and MCP servers run outside your shell's activated venv. Below, replace `/path/to/venv` with that venv: `$HOME/.venvs/reckon-mcp` if you used pip as above, or `<clone>/.venv` for a development checkout. With uv, use the folder that `uv tool dir --bin` prints instead of `/path/to/venv/bin`.

**1. The MCP server.** Project scope writes `.mcp.json` in the project root. Claude Code reads MCP servers from there, not from `.claude/settings.json`.

```bash
claude mcp add --scope project reckon -- /path/to/venv/bin/reckon-mcp
```

or write `.mcp.json` yourself:

```json
{
  "mcpServers": {
    "reckon": {
      "command": "/path/to/venv/bin/reckon-mcp",
      "args": []
    }
  }
}
```

Claude Code asks you to approve project-scoped servers the first time it sees them.

**2. The hooks** go in `.claude/settings.json` (project) or `~/.claude/settings.json` (all projects):

```json
{
  "hooks": {
    "PostToolUse": [
      { "matcher": "*", "hooks": [{ "type": "command", "command": "/path/to/venv/bin/reckon-hook post-tool-use", "timeout": 10 }] }
    ],
    "PostToolUseFailure": [
      { "matcher": "*", "hooks": [{ "type": "command", "command": "/path/to/venv/bin/reckon-hook post-tool-use", "timeout": 10 }] }
    ],
    "Stop": [
      { "hooks": [{ "type": "command", "command": "/path/to/venv/bin/reckon-hook stop --system-message", "timeout": 30 }] }
    ]
  }
}
```

[Why it's wired this way](https://github.com/SidScott1410/reckon-mcp/blob/main/docs/HOW-IT-WORKS.md#wiring-notes).

## What it exposes

| | name | what it returns |
|---|---|---|
| resource | `reckon://session/current/health` | burn rate ($/hour over the last 30 min), efficiency ratio, active loop warnings, receipt |
| tool | `audit_agent_trajectory(window_minutes=30)` | every tool call classified with its dollar cost, the loops found, where the breaker fires, recovery advice |
| tool | `get_fresh_eyes_brief(project_dir=None)` | the Fresh-Eyes brief on demand: the failing tests' source and assertions, `git diff --stat`, which `python`/`pytest` run, stale bytecode. No conversation in it, so a clean sub-agent can diagnose from it |
| tool | `recommend_model_routing(task_complexity, latency_target_ms)` | stay on Opus or Sonnet, route to Haiku, or self-host, with the list prices and berth predictions behind the call |
| tool | `estimate_deployment_frontier(model, prompt_tokens, output_tokens, sla_ttft_ms)` | predicted cost per million served tokens and p95 latency on MI300X, H100, A100 and L40S, with SLA feasibility and the Pareto frontier |
| tool | `stretch_delegate(task, verify_command, files)` | runs one bounded sub-task on Haiku or Sonnet in your checkout, checks the result, puts the diff through the security gate, and hands it back if it stalls. The server packs the worker's brief from disk, and tests that failed before the work don't count against it. Always loaded, unlike the other tools, which Claude Code looks up when needed; `"alwaysLoad": false` in the server's config defers it too. See [how it works](https://github.com/SidScott1410/reckon-mcp/blob/main/docs/HOW-IT-WORKS.md#stretch-delegate-bounded-work-to-a-cheaper-model) |
| tool | `heal_guardrails(project_dir, all_projects)` | `reckon heal` from inside Claude Code: shows the exact `CLAUDE.md` diff in a form, and writes it only if you approve |
| skill | `rate-limit-stretcher` | teaches Claude when to delegate and when not to. Claude Code loads it from the server in interactive sessions (2.1.331 or newer), not in `claude -p`. The rule itself is also in the server's instructions, which reach both |
| hook | `reckon-hook post-tool-use` | circuit breaker: the same failure 3 times, a patching plateau (3 edit-and-test cycles that pass no new test), or more than $1.50 spent while one failure keeps recurring. Each trip hands Claude the Fresh-Eyes brief inline |
| CLI | `reckon heal [--apply]` | this repo's recurring traps, mined from past sessions: the top three time and budget sinks, and `CLAUDE.md` guardrails (preview; `--apply` writes them, idempotently) |
| CLI | `uvx --from reckon-runtime reckon report` | nothing to install first: what your agents spent and how much went into loops, across every past session, as totals only. Add `--days N` for recent work or `--json` for the raw totals. It sends nothing. If you want to help measure how often real sessions loop, read the `--json` output first, then email it yourself to sidney@reckonresearch.com. [What it counts, and what it never prints](https://github.com/SidScott1410/reckon-mcp/blob/main/docs/HOW-IT-WORKS.md#reckon-report-your-own-totals) |
| hook | `reckon-hook stop` | the one-line receipt above, and the net saving if the session delegated |

## Where this is going

**The goal: an agent you can leave alone with a budget.** It should know what it has spent, whether that bought progress, when to change course, and which model each piece of work deserves. The meter, the breaker, the repo memory and the cheaper worker are built. Next is joining them up so it happens without you asking.

**What we're working on**

1. **Now: prove the cheaper handover live.** Opus delegates by itself now ([14 of 15](https://github.com/SidScott1410/reckon-mcp/blob/main/evals/results/delegation_probe2_2026-12-22/README.md) bounded tasks, and none of the 6 it should keep). But on the tasks a worker solved, the workers cost $0.47 and Opus's own part cost $2.84. So Opus now writes one sentence and the server packs the rest from disk, tests that were already broken no longer hand good work back, and the result is made to be judged in one reply. [Replayed offline](https://github.com/SidScott1410/reckon-mcp/blob/main/evals/results/handover_replay_2026-12-23/README.md), that cuts what Opus writes by 86% and projects its oversight at 15% of the solo cost, down from 45%, once Claude Code's fixed startup prompt is set aside. With the startup, a small task in a fresh session stays near 46%, so the gain should show in open sessions and on larger tasks. Next: a live run to measure it.
2. **Next: a better estimate of Opus alone.** Receipts now count what Opus spends on handing over and reviewing. What's left is the guess at what Opus alone would have cost, which was 53% too high on 3 new tasks and is the main reason single receipts are off.
3. **Then: long, messy, real sessions.** Traps and benchmarks are the easy part. The milestone is a base rate: how often real sessions loop and what it costs, across many developers. `reckon report` is built to collect it, with your consent.
4. **The big one: proof of progress without a test suite.** "A test passed" is a strong signal, but much real work has no tests. Solve that, and "keep going while the money is buying progress" becomes something you can say to any agent. An opt-in version is built ([`RECKON_AUTONOMY_BUDGET_USD`](https://github.com/SidScott1410/reckon-mcp/blob/main/docs/HOW-IT-WORKS.md)). Its [first live test](https://github.com/SidScott1410/reckon-mcp/blob/main/evals/results/budget_autonomy_2026-12-22/README.md) ended early as "not testable" and exposed the flaw to fix: throwaway scripts counted as progress. Since v0.7.0 a [reachability graph](https://github.com/SidScott1410/reckon-mcp/blob/main/src/reckon_mcp/reachability.py) gives new code credit only when the project uses it. [Replayed offline](https://github.com/SidScott1410/reckon-mcp/blob/main/evals/results/reachability_replay_2026-12-23/README.md), the gate ends 3 of 3 runaway sessions, 0 of 74 productive ones and 0 of 25 in a holdout. Next: a live test, registered in advance, on tasks it has never seen.

Also open: telling a new error in the same test apart from the same failure, finding a live setting where models plateau unaided, a labelled corpus of real loops to set the thresholds, and how often `reckon heal` finds a useful rule in real history.

Items 2 to 4 are research. The results will be published whichever way they fall. If you've watched an agent burn an hour on nothing, [open an issue](https://github.com/SidScott1410/reckon-mcp/issues) and tell us what it was doing; please don't paste private transcripts.

## Go deeper

| | |
|---|---|
| [The Oversight Tax](https://github.com/SidScott1410/reckon-mcp/blob/main/papers/01-the-oversight-tax-positioning.md) | position paper: the cost of supervising agents, and five predictions dated June 30, 2027 ([PDF](https://github.com/SidScott1410/reckon-mcp/blob/main/papers/01-the-oversight-tax-positioning.pdf)) |
| [Methodology and Results](https://github.com/SidScott1410/reckon-mcp/blob/main/papers/02-reckon-methodology-and-results.md) | the formal specification of both tiers, the protocols with their hashes, and every result ([PDF](https://github.com/SidScott1410/reckon-mcp/blob/main/papers/02-reckon-methodology-and-results.pdf)) |
| [THESIS.md](https://github.com/SidScott1410/reckon-mcp/blob/main/THESIS.md) | why agents need economic proprioception, and the open questions |
| [How it works](https://github.com/SidScott1410/reckon-mcp/blob/main/docs/HOW-IT-WORKS.md) | every rule, the brief, delegation, pricing and fallbacks |
| [Evidence](https://github.com/SidScott1410/reckon-mcp/blob/main/docs/EVIDENCE.md) | the breaker's A/B tests, and how to run the evals |
| [Results](https://github.com/SidScott1410/reckon-mcp/tree/main/evals/results/) · [Registrations](https://github.com/SidScott1410/reckon-mcp/tree/main/evals/registrations/) | raw logs, reports and the protocols written before each test |
| [Demo](https://github.com/SidScott1410/reckon-mcp/blob/main/demo/README.md) | a sandbox with a real trap, to watch a live model thrash and recover |

## Status

v0.7.0, on PyPI as [`reckon-runtime`](https://pypi.org/project/reckon-runtime/). New in this release: the opt-in budget gate credits new code only when the project uses it, and rewriting one file in circles earns nothing. It runs on your machine, and `reckon report` never sends anything. Claude Code's transcript format is undocumented and changes; unknown lines are skipped and counted (`skipped_lines`).

Apache-2.0. Built by [Sidney Scott](https://www.sidney.fyi) at Reckon Research.
