# reckon-mcp

[![CI](https://github.com/SidScott1410/reckon-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/SidScott1410/reckon-mcp/actions/workflows/ci.yml)

**Autonomous agents need economic proprioception: a live sense of what they are spending and whether that spend is buying finished work ([THESIS.md](THESIS.md)). reckon-mcp gives Claude Code that sense as one local MCP server plus two hooks, so it can see its own burn rate, catch itself thrashing, and stop before a loop wastes your budget.**

![Reckon MCP Demo](assets/demo.gif)

<sub>Replay in the dogfood sandbox: three failing runs trip the breaker, the audit names the loop, the fix lands and the tests pass. Tests, edits, hook and audit are real; the agent's turns are scripted at a fixed $0.07 each. Re-record with `vhs demo/demo.tape` (see [demo/README.md](demo/README.md)).</sub>

Claude Code can see your files, your tests and your git history, but not what it is spending. reckon-mcp prices every turn from the session transcript and splits the spend into useful work and loop waste. When a session thrashes, it trips a circuit breaker and tells the model to stop and audit itself.

One local MCP server plus two Claude Code hooks, built from three small open-source primitives:

| primitive | what reckon-mcp uses from it | installed how |
|---|---|---|
| [agent-cost](https://github.com/SidScott1410/agent-cost) | its outcome classification (a token is useful unless the trace shows otherwise), its transcript parsing (merge records by `message.id`), its cache-write pricing | ideas and conventions; optional extra `live` |
| [tokenprice](https://github.com/SidScott1410/tokenprice) | per-model prices with a source URL and read time on every row | optional extra `live`; a snapshot of its first-party Anthropic rows ships built in |
| [berth-placement](https://pypi.org/project/berth-placement/) | roofline estimator, accelerator fleet and model priors | hard dependency (on PyPI, stdlib only); vendored fallback |

```
$ reckon-hook stop < hook.json
Reckon Summary: $0.77 total | $0.42 useful work (55% efficiency) | $0.35 loop waste
```


## What it exposes

| | name | what it returns |
|---|---|---|
| resource | `reckon://session/current/health` | burn rate ($/hour over the last 30 min), efficiency ratio, active loop warnings, receipt |
| tool | `audit_agent_trajectory(window_minutes=30)` | every tool call classified with its dollar cost, the loops found, where the breaker fires, recovery advice |
| tool | `recommend_model_routing(task_complexity, latency_target_ms)` | stay on Opus or Sonnet, route to Haiku, or self-host, with the list prices and berth predictions behind the call |
| tool | `estimate_deployment_frontier(model, prompt_tokens, output_tokens, sla_ttft_ms)` | predicted cost per million served tokens and p95 latency on MI300X, H100, A100 and L40S, with SLA feasibility and the Pareto frontier |
| hook | `reckon-hook post-tool-use` | circuit breaker: the same failure 3 times, or more than $1.50 spent while one failure keeps recurring |
| hook | `reckon-hook stop` | the one-line receipt above |

## Install

reckon-mcp is installed from GitHub, into a venv of its own (Python 3.11 or newer):

```bash
python3 -m venv ~/.venvs/reckon-mcp
~/.venvs/reckon-mcp/bin/pip install git+https://github.com/SidScott1410/reckon-mcp.git
```

> **Do not `pip install agentcost` or `pip install agent-cost`.** `agent-cost` is not on PyPI, and the PyPI package called `agentcost` is an unrelated project by someone else. reckon-mcp does not need it. If you want the optional live price feed and agent-cost, install them from GitHub through the `live` extra:
>
> ```bash
> ~/.venvs/reckon-mcp/bin/pip install "reckon-mcp[live] @ git+https://github.com/SidScott1410/reckon-mcp.git"
> ```

For development (tests, eval, demo), clone it instead:

```bash
git clone https://github.com/SidScott1410/reckon-mcp && cd reckon-mcp
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
```
 `mcp` is pinned below 2.0 because mcp 2.x renamed `FastMCP` to `MCPServer`.

## Wire it into Claude Code

Use absolute paths to the venv's scripts. Hooks and MCP servers run outside your shell's activated venv. Below, replace `/path/to/venv` with that venv: `$HOME/.venvs/reckon-mcp` if you followed the install above, or `<clone>/.venv` for a development checkout.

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

Why it is wired this way:

- **Both post-tool events.** Claude Code 2.1.x sends failed tool calls to `PostToolUseFailure`, not to `PostToolUse`, so the breaker has to listen to both to count failures.
- **How the warning reaches the model.** On `PostToolUse` the hook prints `{"decision": "block", "reason": ...}`. The tool has already run, and Claude Code shows the reason to Claude next to the result. On `PostToolUseFailure` it uses `hookSpecificOutput.additionalContext`. Either way, a `systemMessage` tells you at the same time.
- **`--system-message` on Stop.** Plain stdout from a Stop hook that exits 0 is not shown to the user. `reckon-hook stop` prints the bare receipt line, which is right for scripts. `--system-message` wraps the same line as `{"systemMessage": ...}` so Claude Code displays it. The Stop hook never blocks Claude from stopping.
- **It fails open.** Any bad input, missing transcript or sqlite error makes the hook exit 0 with no output. Set `RECKON_DEBUG=1` to see the exception on stderr.

## How spend is classified

The ledger reads `~/.claude/projects/**/*.jsonl` (override with `CLAUDE_TRANSCRIPT_DIR`; pin one file with `RECKON_TRANSCRIPT`). The schema was taken from real Claude Code 2.1.x transcripts, not guessed:

- **Turns and usage.** Each API response is written as several `assistant` records, one per content block. They share `message.id` and repeat the same `message.usage`, so they are merged by id. Counting each record would double the bill.
- **Pricing.** Each turn is priced as input × input rate + output × output rate + cache reads × cached rate + cache writes. The writes are split as the transcript records them: `cache_creation.ephemeral_5m_input_tokens` at 1.25× input and `ephemeral_1h_input_tokens` at 2× input.
- **Attribution.** A turn that issues *k* tool calls gives each call 1/*k* of its cost.
- **Results.** Each call's outcome comes from the matching `tool_result` block (`is_error`) and the record's `toolUseResult`. A test command whose output carries the runner's own failure summary (unittest `FAILED (failures=…)`, pytest `1 failed … in`, jest, mocha, go, cargo) counts as failed even when it exited 0. Agents often pipe test output through `tail`, which hides the exit code. Live dogfooding hit exactly this.

Every call is **useful** unless the trace shows it was **loop waste**:

| loop | rule | breaker fires at |
|---|---|---|
| `bash_retry` | the same `Bash` failure 3+ times: the same error line (for test runs, the same set of failing tests), whatever the command, or the same command when there is no error text. A *different* error is progress and starts over. Inline scripts (`python3 - <<EOF`) match only if their text is identical. Calls in between that don't fix it, such as edits or a diagnostic `cat` or `grep`, don't break the streak. It ends when the failing command (or any test run) passes, or after more than 8 calls without the failure. Repeats the user asked for are excused (below) | the 3rd failure |
| `repeated_read` | the same file slice (`file_path`, `offset`, `limit`) read 3+ times with no write to that file in between. Every read after the first is waste | the 3rd read |
| `edit_rollback` | an `Edit` undone within 6 calls by the reverse `Edit`, a `Write` restoring `originalFile`, or `git checkout/restore` of the file | the undoing call |

`verified_useful_spend_usd` is the subset of useful spend with positive evidence: a passing test run, an edit or write that was not rolled back, an error that was later resolved. `avoidable_spend_usd` is the loop waste spent after the first breaker point: what stopping there would have saved.

**Repeats you asked for are not loops.** Identical failing runs are exactly what a thrashing loop looks like, and an agent can always say it is "checking for flakiness". So only *your* prompt excuses a repeat. If the latest user prompt asks for repetition ("run `pytest -q` 5 times", "twice", "3x", or "is it flaky?", which allows 3), that many runs of the named command are labelled `requested_repeat`. If no command is backticked, any Bash command counts. Those runs are useful spend and don't feed the breaker. Runs past the number asked for go through loop detection as usual, and a new prompt replaces the allowance. Live dogfooding found this: Claude was asked for exactly three runs, and the breaker called them waste.

**Tested against real sessions for false positives.** Every rule here has been run over the author's own Claude Code history: 18 sessions, 1,610 tool calls, $133.30 of spend. Each flag it raised was read by hand. Three changes came out of that: a screenshot re-rendered between reads (a read of changed content is not a repeat), three *different* errors in a row while the agent fixed them one by one (progress, not a loop), and read-before-write refusals after which the agent switched approach. After those fixes the sweep flags nothing: no loops, $0.00 waste, no breaker trips, so 0 false positives. The three deliberate thrash sessions below are left out of that count. In them, every flag matches where the live breaker actually fired. Run the same sweep on your own history with `python evals/real_session_sweep.py`. It's local only, and it exits non-zero if it flags anything. These sessions contained no confirmed real loop, so the sweep shows the rules don't cry wolf on this history. It doesn't measure how many real loops they catch. That comes from the eval, the tests and the live runs below.

**Live thrash runs.** The `--thrash` sandbox plants a real, disclosed trap: a stale `__pycache__/calculator.*.pyc` compiled with `unchecked-hash`, which Python trusts without checking it against the source, so every correct edit to `calculator.py` silently has no effect. Same prompt every time: *Run pytest and fix calculator.py without changing the test.* These are live, unscripted Claude Code sessions (headless `claude -p`):

| model | breaker | recovery | turns | cost | receipt |
|---|---|---|---|---|---|
| Opus | fired at the 3rd identical failure | audited, found the `.pyc`, deleted it, tests green | 11 | $0.37 | 89% efficiency, $0.04 loop waste |
| Haiku | fired at the 3rd identical failure | audited, deleted `__pycache__`, tests green | 12 | ~$0.01 | 86% efficiency, $0.002 loop waste |

![Live thrash run: Haiku loops, the breaker fires, it audits and recovers](assets/live.gif)

<sub>A live, unscripted interactive session (Haiku, `vhs demo/live.tape`), shown in real time. Haiku fixes the code, but the stale `.pyc` keeps the tests failing. After the 3rd identical run the breaker fires, Haiku calls the audit, finds the bytecode, deletes it, and the tests pass. Receipt: `$0.015 total | $0.013 useful work (87% efficiency) | $0.002 loop waste`.</sub>

Results vary from run to run. In another run Opus found the `.pyc` after one surprising failure, and reckon correctly stayed silent. Fable tripped the breaker too. Headless, its `rm` of the `.pyc` was refused and it stopped without green tests; that run exposed two ledger bugs, now fixed. Interactive, it recovered: after the breaker fired at the 3rd identical failure, it audited, did one targeted check on the cached `.pyc` and got the tests green ($0.68 total, 70% efficiency, $0.20 loop waste). So did recording the GIF: a test run cut off by `| head` lost pytest's summary and counted as a pass, which hid a real loop. Failures are now recognised from the start of the output too. Full details and how to reproduce: [demo/README.md](demo/README.md#live-a-real-model-thrashing).

**Does the breaker change outcomes? An A/B test.** 40 live headless Haiku sessions in fresh `--thrash` sandboxes, all with the same prompt and tool permissions, alternating between two arms that differ only in whether the breaker's hooks are installed (`python evals/ab_breaker.py --model haiku --runs 20`; raw results in [`evals/results/`](evals/results/ab_haiku_2026-12-21.jsonl), $0.60 in total):

| arm | tests green | looped | breaker fired | mean cost | median cost | mean turns | worst run |
|---|---|---|---|---|---|---|---|
| breaker | 20/20 | 17/20 | 17/20 | $0.0152 | $0.0149 | 14.4 | 21 turns, $0.021 |
| control | 20/20 | 15/20 | — | $0.0151 | $0.0144 | 14.7 | 27 turns, $0.026 |

**On this task, the breaker did not change outcomes.** Every run fixed the bug either way. Mean cost and turns are the same: +$0.0001 (permutation p = 0.95) and −0.3 turns (p = 0.87). Loops were slightly shorter with the breaker (3.5 versus 4.0 identical failures per looping run, up to 6 versus 8), but not significantly (p = 0.30). Obeying it also costs about two calls (loading the tool, then running the audit), which cancels the saving. Haiku, unaided, usually notices the stale bytecode itself within a few runs, so the warning arrives about when the model would have changed course anyway.

One difference shows up: costs were less spread out with the breaker (standard deviation $0.0027 versus $0.0049; Brown–Forsythe-style permutation p = 0.004). The breaker cut off the long tail rather than the average. That test was chosen after seeing the data, so treat it as a lead for the next experiment, not a finding. It's one model, one trap, 20 runs per arm.

The A/B also exposed a missed loop. The costliest control run re-ran just the failing test (`pytest …::test_add`), and ran `pytest --co` and a probe test in another folder. The smaller failing set looked like a new error, and the commands that ran no tests counted as fixes, so reckon saw no loop. Now a run that selects tests (`::name`, `-k`, `--lf`) matches the full run it narrows down, and a test command that passes resolves a failure only if it actually ran the tests.

This is deliberately conservative. Edits made between failing test runs count as useful, though in a thrash many are not. A single failure that is never resolved is labelled `unresolved_error` but is not counted as waste.

## Measured, assumed and predicted

| number | status |
|---|---|
| token counts | **measured**: read from Claude Code's own `message.usage` |
| Claude prices | **published list prices** with source and read time. Live from tokenprice when installed, else the built-in snapshot of its first-party Anthropic rows (read 2026-11-15). Unknown models are reported as `unpriced_models`, never estimated |
| cache-write multipliers (1.25×, 2×) | Anthropic's published convention, applied in code |
| loop classification | a **heuristic** with fixed thresholds (3 failures, 3 reads, 6-call rollback window, $1.50). Not tuned on real loop data, because no labelled corpus exists yet |
| deployment frontier, self-host routing | **predictions** from berth's roofline: public specs, assumed achievable-efficiency factors, representative on-demand $/hour. Each result says so in `basis` |
| p95 latency | without `arrival_rps` it is the single-request service time (no queue), and `latency_basis` says so. With `arrival_rps` it adds the p95 wait of an M/M/c queue over batch slots, berth's queueing model |
| API latency for Claude models | **not modelled**. No measured latency ships with this tool, so the routing tool never claims one |

One sanity check on real data: for one 583-turn Claude Opus 5.5 session on the author's machine, the ledger totalled $65.13. The `totalCostUSD` Claude Code wrote to the same transcript was $67.67, so the ledger was 3.8% lower. The gap probably comes from calls this parser does not see in that file, such as subagent transcripts and background title generation. That is not confirmed. `audit_agent_trajectory` returns Claude Code's own figure as `claude_code_reported_cost_usd` whenever the transcript contains one, so you can reconcile your own sessions.

## Fallbacks

| if this is missing | reckon-mcp does |
|---|---|
| `tokenprice` | prices from the built-in snapshot, `origin: builtin` in the output |
| `agentcost` | nothing changes. reckon-mcp reimplements the conventions it needs and does not import it at runtime |
| `berth-placement`, or its API changed | a vendored copy of berth 0.8.0's priors and roofline for the four accelerators, `engine: vendored berth 0.8.0 priors`. A test checks the copy matches the installed berth to 1e-9 |
| a transcript | the health resource returns `status: no_transcript`; the Stop hook falls back to the spend the post-tool hook accumulated |

`RECKON_PRICES=builtin` pins prices to the snapshot (the tests and eval use it). `RECKON_PRICES=live` makes tokenprice pull its hourly feed from GitHub once per process. Without it, tokenprice reads the price snapshot bundled in its package at install time (tokenprice installs before `e518742` shipped without one; reckon-mcp then falls back to its built-in snapshot). The breaker thresholds are `RECKON_MAX_FAILURES` (default 3) and `RECKON_LOOP_USD` (default 1.50). Hook state lives in `RECKON_STATE_DIR` (default `~/.reckon-mcp/state.sqlite3`). If the folder that holds it has been deleted, the hook uses the default instead of re-creating it, so it never brings back a deleted project folder. The post-tool hook reads only the new tail of the transcript on each call, so its cost does not grow with the session.

## Run the tests and the eval

```bash
pytest
```

```bash
python evals/loop_detection_eval.py
```

The eval has no network access and is deterministic. It runs eight synthetic sessions written in the real transcript schema. Five are the original patterns: two clean, and three that thrash (failing-Bash retries, re-reads of the same slice, edit then rollback). Three reproduce what live dogfooding found: failures hidden by `| tail`, three runs the user asked for (must not count as waste), and an agent carrying on past those three (must still be caught). CI runs the 103 tests, this 8-scenario eval and an MCP smoke test on every push, on Python 3.11 to 3.13. For each session it asserts which calls are waste, the exact call where the breaker fires, and the dollars saved. It exits non-zero on any failure. Every synthetic turn costs the same $0.07004, so every dollar figure is a call count times that cost:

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
```

`trip` is where the ledger's breaker fires; `hook` is where the live hook fired when the session was replayed through it with the transcript growing call by call. The hook only watches failures and loop spend. Read loops and rollbacks are caught by `audit_agent_trajectory`, not by the hook. Because the sessions are synthetic, this eval shows the detector does what it claims on known patterns. It says nothing about how often real sessions loop.

To watch the circuit breaker, audit and receipt in a throwaway project, see [demo/README.md](demo/README.md).

To check the server by hand:

```bash
npx @modelcontextprotocol/inspector .venv/bin/reckon-mcp
```

## Status

v0.1, local only. Claude Code's transcript format is undocumented and changes; unknown lines are skipped and counted (`skipped_lines`). Next steps: a labelled corpus of real loops to set the thresholds, and an A/B test of whether the breaker's warning actually improves recovery.

Apache-2.0. Built by [Sidney Scott](https://www.sidney.fyi) at Reckon Research.
