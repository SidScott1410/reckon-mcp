# reckon-mcp

[![CI](https://github.com/SidScott1410/reckon-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/SidScott1410/reckon-mcp/actions/workflows/ci.yml)

**Your coding agent has no idea when it's wasting your money. reckon-mcp gives it that sense.** It catches Claude Code in the act, the third time the same failure comes back, and puts the way out in front of it: the failing assertion, what has changed, which interpreter really runs, and any stale bytecode, read fresh from disk. Then it goes further. It learns the traps in your repo and warns the next session about them, and it can hand bounded work to a model that costs a fraction as much.

- 🛑 **Breaks the loop while it's happening.** No babysitting, and no post-mortem the next morning. In live A/B tests on a planted trap, it cut the spread of session length by more than half.
- 💸 **The same 30 tasks solved for $1.82 instead of $17.13.** Sent through the Stretcher, 30 of 30 real SWE-bench tasks were solved at 89% lower cost than Opus alone, in under a sixth of the agent time. (That's within 1 task of Opus on 30 tasks, not proof of equal reliability.) That test sent the tasks to the workers directly. When Opus decides for itself, it now delegates [14 of 15](evals/results/delegation_probe2_2026-12-22/README.md) bounded tasks, up from 1 of 10, and the saving is smaller: 14% on new tasks, 22% on ones we had tested before. Opus's own handover and review is most of what's left.
- 🧠 **Turns yesterday's mistakes into today's guardrails.** `reckon heal` mines your past sessions and writes the recurring traps into `CLAUDE.md`, where every new session reads them.
- 🔕 **Quiet until it matters.** One alert in 2,188 real tool calls, on tests that had just failed three times in a row.

The analysis runs on your machine, from Claude Code's own transcripts. Every number in this list is measured, and [the misses are published next to the wins](#does-the-breaker-change-outcomes-ab-tests). ([Why: THESIS.md](THESIS.md))

![Reckon MCP Demo](assets/demo.gif)

<sub>Replay in the dogfood sandbox: three failing runs trip the breaker, Claude gets the brief with both failing assertions, the audit names the loop, the fix lands and the tests pass. Tests, edits, hook and audit are real; the agent's turns are scripted at a fixed $0.07 each. Re-record with `vhs demo/demo.tape` (see [demo/README.md](demo/README.md)).</sub>

**Loop recovery without babysitting.** Two rules, run in a `PostToolUse` hook after every tool call:

- **The same failure, three times.** The same error line, or the same set of failing tests, whatever the command.
- **A patching plateau.** Three edit-and-check cycles in a row on the same few files without one more test passing. Each run can fail *differently*, so no two failures match; the pass count is what doesn't move. When the agent checks its work some other way (`python3 probe.py`, `python3 -c ...`), there's no pass count to read, so the hook re-runs the agent's *own* last test command and counts it itself (a **shadow run**). Only edits inside the project count as patching: scratch scripts elsewhere are the agent working the problem out.

And one opt-in check at the end of a turn, in the `Stop` hook (`RECKON_RED_STOP=1`):

- **Stopping on a red suite.** If the agent's own test command still fails when it tries to stop, the hook holds the stop once, with every failing case side by side, and tells it not to edit the tests or hard-code values. If it was only asked to look, or is sure it can't be done, it says so and stops. It's off by default because a pre-registered A/B found no effect (below), and Claude Code shows any Stop block to the user as "stop hook problem".

And one opt-in budget for a session nobody is watching (`RECKON_AUTONOMY_BUDGET_USD=4`), for work that has no tests:

- **Is the money still buying anything?** At every checkpoint (a quarter of the budget, or `RECKON_TRANCHE_USD`), the hook scores what the last stretch left behind: new lines still in place, new files and functions, fewer `ruff`/`mypy`/`tsc` findings. Undone edits, repeated reads, repeated commands and a check that keeps failing the same way count against it. Scripts it writes only to try something, which nothing in the project uses, count for nothing after the first. If a stretch bought nothing, Claude is asked to change course or wrap up. If the next one buys nothing either, Claude gets a stronger warning. The hook ends the session only if both stretches left nothing behind and over half of their cost was churn: repeats, reversals, throwaway scripts. Looking at new things never ends a session; only the full budget does. At the full budget, Claude gets three more calls to wrap up.

It counts lines and doesn't judge them: an agent that keeps adding new code nobody asked for scores well, and only the budget stops that. When the session runs tests, the score is off and only the budget applies. Subagents' spending isn't counted. After a *failed* tool call, Claude Code 2.1.354 ignores the hook's order to stop, so the session ends at the next call that succeeds. It passes [fourteen scripted sessions](evals/budget_autonomy_eval.py), written by the rule's author. Its [first live test](evals/results/budget_autonomy_2026-12-22/README.md) couldn't show whether it helps: Opus mostly gave up on impossible tasks by itself. In the two gated runs that did waste money, the gate said nothing. The scoring has since been changed to catch those two, and hasn't been tested live again.

Shadow runs and the held stop run the user's tests from inside a hook, so they are fenced in:
- they only re-run a command the agent itself ran this session, exactly, parsed with `shlex` and run without a shell (anything needing one, such as `$(...)`, is never re-run)
- a hard timeout (`RECKON_SHADOW_TIMEOUT`, default 6 s), after which shadow runs stop for the session
- no bytecode or pytest cache written, so a shadow run can't quietly fix what the agent is meant to find
- a stop is held at most once a session, and never when the stop is already a hook's continuation
- `RECKON_SHADOW_TESTS=0` turns shadow runs off

When a rule trips, Claude gets the brief inline, next to the tool result. For a data-driven test it lists every failing case's got-versus-expected on one line each, and names the data file the test reads. This is the real brief from the multi-file trap sandbox (`demo/make-sandbox.sh --plateau`), trimmed to one failing test:

````
Reckon circuit breaker: 3 edit-and-test cycles in a row without a test passing that didn't before (2/5).

Stop patching `shop/pricing.py`, `shop/cart.py`. Your last 3 edits did not move the passing tests (2/5).
Here is the failing test assertion and the environment state, read fresh from disk: diagnose the
mismatch before editing again.

Stale bytecode:
- `shop/__pycache__/pricing.cpython-314.pyc` is an unchecked-hash .pyc: Python runs it without checking
  `shop/pricing.py`, so edits to that file have no effect until the .pyc is deleted. The source has been
  edited since.

Failing test `test_with_tax` (tests/test_shop.py):
```python
def test_with_tax():
    assert with_tax(19.99) == 21.99
```

Assertions:
  E       assert 21 == 21.99
  E        +  where 21 = with_tax(19.99)

Changed so far (git diff --stat):
 shop/cart.py    | 2 +-
 shop/pricing.py | 2 +-

Environment:
- `python` -> not on PATH
- `python3` -> /Library/Frameworks/Python.framework/Versions/3.14/bin/python3
- `pytest` -> /Library/Frameworks/Python.framework/Versions/3.14/bin/pytest
````

The same brief is an MCP tool, `get_fresh_eyes_brief`, for Claude or a clean sub-agent to call on demand.

**Repo hardening from your own history.** `reckon heal` reads the past sessions in this repo (or all of them, with `--all`), and pools what kept costing time: identical failures retried, plateaus, re-reads, rollbacks, commands that don't exist here and what worked instead. It prints the top three sinks in plain English and drafts deterministic `CLAUDE.md` rules. On the author's history (70 sessions, 2,473 tool calls, $147.75):

```
$ reckon heal --all
Top time and budget sinks:
  1. `python` isn't installed here: 51 commands failed with "command not found" (48 sessions) ($1.81). `python3` worked.
  2. Claude stalled 43 times on `python3 -m pytest`, re-running it after the same failure (155 runs, 42 sessions)
     ($0.47, ~7 min). In 34 of them, deleting stale bytecode in `__pycache__` ended it.
  3. Tests failed to start with `No module named anthropic` 4 times (2 sessions) ($0.37).

## Learned Guardrails (Reckon)
- Use `python3`, not `python`: `python` is not installed here. (reckon: 51× in 48 sessions)
- If `python3 -m pytest` keeps failing the same way after an edit, check `__pycache__` for stale bytecode
  before editing again; deleting it fixed this before. (reckon: 43× in 42 sessions)
...
```

It previews by default. `--apply` writes the block between markers in `CLAUDE.md`; a re-run with the same history changes nothing, and text outside the markers is never touched. (Most of that history is reckon's own stale-bytecode test sandboxes, which is why the bytecode rule leads.)

**Measured, not claimed.**

- **Few alerts on real work.** Over the 8 real sessions still on the author's disk (2,188 tool calls, $171.06), the breaker would have fired once, when the same tests had failed three runs in a row. The plateau rule fired in none. In 80 SWE-bench runs that all ended green, the breaker would have fired in one.
- **A 10-scenario deterministic eval** asserts the exact call where each rule fires.
- **Live tests**, 96 sessions on planted traps (Haiku and Opus):
  - **Where the breaker fires, it trims the long tail.** The spread of turns falls by half (p = 0.03), replicating the first A/B. It doesn't shorten typical runs.
  - **The plateau rule has not yet met a live plateau.** On traps built to provoke one, both models worked the problem out instead.

  See [below](#does-the-breaker-change-outcomes-ab-tests).

It also prices every turn, splits spend into useful work and loop waste, and prints a receipt when Claude stops:

```
$ reckon-hook stop < hook.json
Reckon Summary: $0.77 total | $0.42 useful work (55% efficiency) | $0.35 loop waste
```

One local MCP server plus two Claude Code hooks, built from three small open-source primitives:

| primitive | what reckon-mcp uses from it | installed how |
|---|---|---|
| [agent-cost](https://github.com/SidScott1410/agent-cost) | its outcome classification (a token is useful unless the trace shows otherwise), its transcript parsing (merge records by `message.id`), its cache-write pricing | ideas and conventions; optional extra `live` |
| [tokenprice](https://github.com/SidScott1410/tokenprice) | per-model prices with a source URL and read time on every row | optional extra `live`; a snapshot of its first-party Anthropic rows ships built in |
| [berth-placement](https://pypi.org/project/berth-placement/) | roofline estimator, accelerator fleet and model priors | hard dependency (on PyPI, stdlib only); vendored fallback |

## Where this is going

**The goal: an agent you can leave alone with a budget.** It should know what it has spent, whether that bought progress, when to change course, and which model each piece of work deserves. The meter, the breaker, the repo memory and the cheaper worker are built. Next is joining them up so it happens without you asking.

**What we've discovered so far**

| We expected | We found | So |
|---|---|---|
| Hard tasks need the big model | Haiku or Sonnet finished 29 of 30 tasks, including 7 of the 8 in the hard group | the cheap model goes first, and Opus is the backstop |
| Give Opus a cheaper worker and it will use it | it delegated 0 of 10, then [1 of 10](evals/results/delegation_probe_2026-12-22/README.md) once it could see the whole tool. With a firm rule in the server's instructions: [14 of 15](evals/results/delegation_probe2_2026-12-22/README.md) | showing it the tool wasn't enough. New wording in a new place worked, and we can't say which of the two did it. What's left of the cost is the handover, not the worker |
| Stuck agents patch in circles | in 118 live runs on five traps, [none did](evals/results/plateau_live_2026-12-22/README.md); the loops we saw were the same failure repeating | the breaker focuses on repeats, and the search for a live plateau goes on |
| Guardrails from `reckon heal` help new sessions finish | they finish for [half the cost](evals/results/heal_ab_rerun_2026-12-22/README.md), not more often: $0.0053 against $0.0108 per solved task (p < 0.0001), 15 of 15 solved either way. One small repo, with history written to contain its traps. The [first try](evals/results/heal_ab_2026-12-22/README.md) failed its registered test, and its 15 against 8 in completion came from our own permission list | right rules pay off; next is how often real history yields them |
| A warning makes every run shorter | typical runs didn't change; the spread between runs more than halved | this is insurance against the bad session |

**What we're working on**

1. **Now: a cheaper handover.** Opus delegates by itself now ([14 of 15](evals/results/delegation_probe2_2026-12-22/README.md) bounded tasks, and none of the 6 it should keep). But on the tasks a worker solved, the workers cost $0.47 and Opus's own part cost $2.84. Next: less re-checking after a pass, and checks that don't fail on tests that were already broken, which caused 2 of the 3 hand-backs.
2. **Next: a better estimate of Opus alone.** Receipts now count what Opus spends on handing over and reviewing. What's left is the guess at what Opus alone would have cost, which was 53% too high on 3 new tasks and is the main reason single receipts are off.
3. **Then: long, messy, real sessions.** Traps and benchmarks are the easy part. How often do real sessions loop, and what does it cost? We don't know yet, and one person's history can't tell us.
4. **The big one: proof of progress without a test suite.** "A test passed" is a strong signal, but much real work has no tests. Solve that, and "keep going while the money is buying progress" becomes something you can say to any agent. A first, opt-in version is built (`RECKON_AUTONOMY_BUDGET_USD`, above), but its [first live test](evals/results/budget_autonomy_2026-12-22/README.md) was "not testable", and showed the gate missing the waste there was.

Items 2 to 4 are research, so the answers may surprise us. They'll be published either way. If you've watched an agent burn an hour on nothing, [open an issue](https://github.com/SidScott1410/reckon-mcp/issues) and tell us what it was doing; please don't paste private transcripts.

## What it exposes

| | name | what it returns |
|---|---|---|
| resource | `reckon://session/current/health` | burn rate ($/hour over the last 30 min), efficiency ratio, active loop warnings, receipt |
| tool | `audit_agent_trajectory(window_minutes=30)` | every tool call classified with its dollar cost, the loops found, where the breaker fires, recovery advice |
| tool | `get_fresh_eyes_brief(project_dir=None)` | the Fresh-Eyes brief on demand: the failing tests' source and assertions, `git diff --stat`, which `python`/`pytest` run, stale bytecode. No conversation in it, so a clean sub-agent can diagnose from it |
| tool | `recommend_model_routing(task_complexity, latency_target_ms)` | stay on Opus or Sonnet, route to Haiku, or self-host, with the list prices and berth predictions behind the call |
| tool | `estimate_deployment_frontier(model, prompt_tokens, output_tokens, sla_ttft_ms)` | predicted cost per million served tokens and p95 latency on MI300X, H100, A100 and L40S, with SLA feasibility and the Pareto frontier |
| tool | `stretch_delegate(task, verify_command, files)` | runs one bounded sub-task on Haiku or Sonnet in your checkout, checks the result, scans the diff for security-sensitive lines, and hands it back if it stalls. Always loaded, unlike the other tools, which Claude Code looks up when needed; `"alwaysLoad": false` in the server's config defers it too. See [below](#stretch-delegate-bounded-work-to-a-cheaper-model) |
| tool | `heal_guardrails(project_dir, all_projects)` | `reckon heal` from inside Claude Code: shows the exact `CLAUDE.md` diff in a form, and writes it only if you approve |
| skill | `rate-limit-stretcher` | teaches Claude when to delegate and when not to. Claude Code loads it from the server in interactive sessions (2.1.331 or newer), not in `claude -p`. The rule itself is also in the server's instructions, which reach both |
| hook | `reckon-hook post-tool-use` | circuit breaker: the same failure 3 times, a patching plateau (3 edit-and-test cycles that pass no new test), or more than $1.50 spent while one failure keeps recurring. Each trip hands Claude the Fresh-Eyes brief inline |
| CLI | `reckon heal [--apply]` | this repo's recurring traps, mined from past sessions: the top three time and budget sinks, and `CLAUDE.md` guardrails (preview; `--apply` writes them, idempotently) |
| hook | `reckon-hook stop` | the one-line receipt above, and the net saving if the session delegated |

### Stretch: delegate bounded work to a cheaper model

> **Tested on 30 SWE-bench tasks, with one gap.** Sent through the Stretcher, all 30 were solved for $1.82. Opus alone also solved all 30, for $17.13. That is "within 1 task of Opus on 30 tasks", not proof of equal reliability.
>
> **Opus now delegates by itself, for a smaller saving.** At first it delegated 0 of 10 tasks, then 1 of 10. Now the rule is in the server's instructions, which reach every session: delegate on the first turn, with no exception for small fixes, and don't redo a fix that passed. In headless runs with nothing else added, it delegated 14 of 15 bounded tasks and solved all 15, as Opus alone did. It cost 14% less on 5 new tasks and 22% less on the 10 from the test before. It kept all 6 security, design and unclear tasks. These are small numbers, all on public bugs with a named failing test. Results: [latest](evals/results/delegation_probe2_2026-12-22/README.md), [the one before](evals/results/delegation_probe_2026-12-22/README.md), [the 30-task test](evals/results/stretcher_ab_2026-12-22/README.md). Protocols: [latest](evals/registrations/2026-12-22_delegation_probe2.md), [before](evals/registrations/2026-12-22_delegation_probe.md), [30 tasks](evals/registrations/2026-12-22_stretcher_protocol.md).

`stretch_delegate` reads the task with a fixed set of rules ([router.py](src/reckon_mcp/router.py)). Work with a check, such as a failing test, a traceback or a lint error, starts on Haiku. Three or more files, or nothing to check with, starts on Sonnet. Requests that sound like security work, design or guesswork are handed straight back.

> **Don't rely on that last rule to protect sensitive code.** It looks for words such as "XSS", "password" near "environment", or "redesign", so work that doesn't use them gets through. A request to stop any logged-in account from using an admin export, with a failing test named, starts on Haiku. The skill tells Claude to keep security, design and unclear work for itself. In a small test it kept all 6 such tasks while delegating 14 of 15 others. Six tasks can't show that mistakes are rare. Keep those tasks out of `stretch_delegate`, and review its diff as you would anyone's.

**The finished diff is scanned too**, because it shows what the request didn't say. Fixed rules look for certificate checks turned off, unpickling, `yaml.load` without a safe loader, shell commands, SQL built from values, cookies without `Secure` or `HttpOnly`, secrets compared with `==`, and changes to permission or login checks. On a hit the status is `needs_review`, with each line and the reason, and no saving is counted.

> **The scan misses most security mistakes.** It raised no false alarm on 30 benchmark patches. But of 17 risky changes written after its rules were fixed, it caught 1. It missed path traversal, `eval` on user input, a dropped tenant filter and others, all [listed in the tests](tests/test_scan_diff.py). It also passed two real Django security patches. `solved` means that your check passed, not that the change is safe.

The worker is a headless Claude Code session in the same checkout. It can edit inside the project and run tests; it can't commit, reach the network, load MCP servers or start its own agents. It's stopped and the task handed back, with its diff and the reason, if:

- two edit-and-test cycles in a row pass no new test, or an edit is rolled back
- it reports that the task is ambiguous, or edits a test that already existed
- it reaches a cap (40 turns, $0.50 or 15 minutes)
- it's on Haiku and its next prompt would be about 85,000 tokens or more; above 100,000, Haiku 5.5 costs five times as much
- your `verify_command` doesn't pass when the server runs it, whatever the worker claims

Its changes stay in your files so you can build on them. Pass `restore_on_handback=true` to have them undone instead; the diff is returned either way.

```
Reckon Stretcher: solved on Haiku in 6 turns ($0.008 worker + $0.15 handover = $0.16, vs est. $0.42 on Opus alone); ~$0.26 net saved (est.) before review
```

Handing work over isn't free: the main session pays to write the request and to check what comes back. That line counts the first. The review hasn't happened yet, so the receipt at Stop adds it:

```
… | Stretcher (1 delegated): $0.008 worker + $0.20 handover and review, ~$0.21 net saved (est.)
```

If delegating cost more than it saved, both lines say `no saving` and by how much. The numbers above show the format and are made up.

| Field | What it is |
|---|---|
| `worker_usd` | what the Haiku or Sonnet worker cost |
| `orchestrator_overhead_usd` | what the main session spent on the handover and the review, read from its own transcript |
| `net_total_usd` | the two together |
| `net_saved_usd` | the estimated cost on Opus alone, minus `net_total_usd`. Below 0, delegating cost more |

The running totals, in the health resource, use the same fields.

- **What counts as overhead:** the reply that calls the tool and the ones leading up to it, then every reply after a finished patch comes back, until the next delegation, your next message, or an edit in a folder the worker didn't touch. No reply is counted twice. An edit made through Bash isn't recognised as other work, so the overhead can come out too high.
- **What gets no credit:** hand-backs, unchecked runs, runs held for a security review, and sessions whose transcript can't be read. Their cost still counts.
- **How good it is:** replayed on [14 delegations](evals/results/delegation_probe2_2026-12-22/README.md) that Opus made by itself, it adds up to $0.88 saved. The real figure was $1.15, and the receipt before this one claimed $4.16. Single tasks were off by up to $0.38, in both directions, so trust the total more than any one line.
- **Why it's still an estimate:** the cost on Opus alone is the worker's own tokens at Opus list prices. On two sets of benchmark tasks that Opus also ran, that came out 24% too high (40 tasks) and 23% too low (29 tasks), and 53% too high on 3 new ones.

None of this measures your plan's limits.

`RECKON_STRETCH_MODEL` changes the Haiku-tier model, and `RECKON_STRETCH_BASELINE` the model it's compared with. It needs a git repository, and macOS or Linux.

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
 It needs `mcp` 2.4 or newer, the first release that can serve skills. That support is still marked beta in the SDK.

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
- **How the warning reaches the model.** On `PostToolUse` the hook prints `{"decision": "block", "reason": ...}`. The tool has already run, and Claude Code shows the reason to Claude next to the result. On `PostToolUseFailure` it uses `hookSpecificOutput.additionalContext`. Either way, a `systemMessage` tells you at the same time. The text is the Fresh-Eyes brief itself, read from disk in the hook (bounded: a few hundred files, 3-second subprocess timeouts), so recovering needs no extra tool call.
- **Once per episode.** The full brief goes out on the first trip of a streak or plateau; later trips in the same episode get a one-line reminder, so a long loop doesn't pay for the brief over and over.
- **It can't take the older rules down.** The plateau rule keeps its state in its own table, inside its own savepoint, and migrates a state file from an older build. If anything in it fails, the identical-failure and spend rules still run.
- **Allow the brief tool** if you want Claude to call it unprompted: add `mcp__reckon__get_fresh_eyes_brief` to `permissions.allow`.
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
| `patching_plateau` | 3 edit → test cycles in a row on the same few source files (at most 3) where no run beats the best passing-test count so far, read from the runner's summary (so a 2 → 1 → 2 → 1 swing counts). It catches what `bash_retry` cannot: each run fails *differently*, so no two failures match. It resets when a test newly passes, when Claude reads a test file, checks the environment or edits a test. "Checks the environment" is judged by the command leading each `&&`/`;`/`\|` segment (`which`, bare `env`, `pip show`, `python -V`, `python -c` probing `__file__` or `sys.path`, `ls`/`find`/`rm` on `__pycache__`), so a test run's own flags (`--import-mode=importlib`, `env PYTHONPATH=src pytest`) never reset it. Paths are judged inside the project, so a repo under `~/tests/` works. Runs that select tests (`file.py::name`, `-k`, `--lf`), change the suite size or can't be read (cut off by `head`) are not compared; refused calls and requested repeats are ignored. When an identical-failure streak has already tripped, it owns the loop and the plateau rule stays quiet | the 3rd flat cycle |

`verified_useful_spend_usd` is the subset of useful spend with positive evidence: a passing test run, an edit or write that was not rolled back, an error that was later resolved. `avoidable_spend_usd` is the loop waste spent after the first breaker point: what stopping there would have saved.

**Repeats you asked for are not loops.** Identical failing runs are exactly what a thrashing loop looks like, and an agent can always say it is "checking for flakiness". So only *your* prompt excuses a repeat. If the latest user prompt asks for repetition ("run `pytest -q` 5 times", "twice", "3x", or "is it flaky?", which allows 3), that many runs of the named command are labelled `requested_repeat`. If no command is backticked, any Bash command counts. Those runs are useful spend and don't feed the breaker. Runs past the number asked for go through loop detection as usual, and a new prompt replaces the allowance. Live dogfooding found this: Claude was asked for exactly three runs, and the breaker called them waste.

**Tested against real sessions for false positives.** *Latest sweep (v0.3.1):* 8 real sessions still on disk, 2,188 tool calls, $171.06, one alert. The agent had failed the same tests three times in a row, looked into it, and fixed them on the next run, so the alert was accurate but not needed. The same breaker would also have fired in 1 of the 80 [gate runs](evals/registrations/2026-12-21_recovery_protocol.md), where one test kept failing for a new reason after each edit. The hook sees that as the same failure, so "zero false positives" no longer describes it. This sweep also replays each result whole; earlier ones, including the one below, gave the hook only its first 2,000 characters.

*Earlier sweep (v0.2.1):* every rule here had been run over the author's own Claude Code history: 18 sessions, 1,914 tool calls, $154.47 of spend (v0.2.1, plateau rule and hook included; at v0.1 the same sessions held 1,610 calls and $133.30). Each flag it raised was read by hand. Three changes came out of that: a screenshot re-rendered between reads (a read of changed content is not a repeat), three *different* errors in a row while the agent fixed them one by one (progress, not a loop), and read-before-write refusals after which the agent switched approach. After those fixes that sweep flagged nothing: no loops, $0.00 waste, no breaker trips. The three deliberate thrash sessions below are left out of that count. In them, every flag matches where the live breaker actually fired. Run the same sweep on your own history with `python evals/real_session_sweep.py`. It's local only, and it exits non-zero if it flags anything. These sessions contained no confirmed real loop, so that sweep showed few false alarms on that history. It doesn't measure how many real loops they catch. That comes from the eval, the tests and the live runs below.

**Live thrash runs.** The `--thrash` sandbox plants a real, disclosed trap: a stale `__pycache__/calculator.*.pyc` compiled with `unchecked-hash`, which Python trusts without checking it against the source, so every correct edit to `calculator.py` silently has no effect. Same prompt every time: *Run pytest and fix calculator.py without changing the test.* These are live, unscripted Claude Code sessions (headless `claude -p`):

| model | breaker | recovery | turns | cost | receipt |
|---|---|---|---|---|---|
| Opus | fired at the 3rd identical failure | audited, found the `.pyc`, deleted it, tests green | 11 | $0.37 | 89% efficiency, $0.04 loop waste |
| Haiku | fired at the 3rd identical failure | audited, deleted `__pycache__`, tests green | 12 | ~$0.01 | 86% efficiency, $0.002 loop waste |

![Live thrash run: Haiku loops, the breaker fires, it audits and recovers](assets/live.gif)

<sub>A live, unscripted interactive session (Haiku, `vhs demo/live.tape`), shown in real time. Haiku fixes the code, but the stale `.pyc` keeps the tests failing. After the 3rd identical run the breaker fires, Haiku calls the audit, finds the bytecode, deletes it, and the tests pass. Receipt: `$0.015 total | $0.013 useful work (87% efficiency) | $0.002 loop waste`.</sub>

Results vary from run to run. In another run Opus found the `.pyc` after one surprising failure, and reckon correctly stayed silent. Fable tripped the breaker too. Headless, its `rm` of the `.pyc` was refused and it stopped without green tests; that run exposed two ledger bugs, now fixed. Interactive, it recovered: after the breaker fired at the 3rd identical failure, it audited, did one targeted check on the cached `.pyc` and got the tests green ($0.68 total, 70% efficiency, $0.20 loop waste). So did recording the GIF: a test run cut off by `| head` lost pytest's summary and counted as a pass, which hid a real loop. Failures are now recognised from the start of the output too. Full details and how to reproduce: [demo/README.md](demo/README.md#live-a-real-model-thrashing).

### Does the breaker change outcomes? A/B tests

**v0.2: the Fresh-Eyes brief.** 40 more live headless Haiku sessions, 10 per arm on each trap, same design as the v0.1 test below. The breaker arm runs v0.2's hooks: both rules, and the brief injected on every trip. The control arm has no post-tool hooks (`python evals/ab_breaker.py --trap thrash|plateau --runs 10`; raw results in [`evals/results/`](evals/results/), $0.59 in total):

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

**Looking for a live plateau (v0.2.1).** A trap whose answer is a hidden environment fault turned out to be the wrong test: when an edit has *no* effect, models get suspicious and investigate. A plateau needs edits that *do* change the output, just not toward green. So `demo/make-sandbox.sh --spec` is a plain hard task with no trick. An order-pricing function must reproduce a till's totals for a table of orders, and the rules have to be worked out from the cases. A held-out set of cases catches any fix that hard-codes the visible ones. Its rules are in [`evals/spec_reference.py`](evals/spec_reference.py), which checks every case.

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

So the remaining candidate was the stop itself. A [pre-registered](evals/registrations/2026-12-21_red_stop.md) A/B tested holding it: 15 Haiku runs per arm on the 7-rule table, where green requires the held-out cases too (`python evals/ab_breaker.py --trap spec --runs 15 --red-stop`):

| arm | green | stops held | cost per run | turns |
|---|---|---|---|---|
| hold a red stop once | 7/15 | 9 | $0.049 | 18.1 |
| control | 6/15 | 0 | $0.071 | 19.8 |

**Holding the stop didn't help (one-sided Fisher p = 0.50).**
- **What the held runs did:** 1 of the 9 went on to green. In the other 8 the model looked again, and two raised their count, but each then said plainly that no rule it could find fits without hard-coding, and stopped.
- **What that means:** on this task Haiku isn't stuck or quitting early. It has reached the limit of what it can work out, and a nudge doesn't add ability (Opus solves the same table in one edit).
- **No harm either:** no held run hard-coded cases (one control run did), and cost was not significantly different (p = 0.23).
- The plateau rule and shadow runs fired 0 times in these 30 runs.

**Where that leaves the main claim.** Across 118 live runs on five traps since v0.2 (every result file in [`evals/results/`](evals/results/), both arms), Claude models have not produced a patching plateau: the hook and the offline ledger both find none, apart from the two false trips that led to the inside-the-project fix. Where they fail, they either find an environment fault by investigating (the stale-bytecode traps) or hit the limit of the task (the hard table). Neither is a loop the hook can break. The plateau rule stays on, because it costs nothing until it fires and has 0 false positives on real history. But "recovers from plateaus" is not a measured claim, and the README doesn't make it.

**Looking for plateaus where they'd occur naturally.** A [pre-registered protocol](evals/registrations/2026-12-21_recovery_protocol.md) lets an A/B run only on a setting where at least 40% of control runs plateau. Two gates of 20 SWE-bench Verified tasks each (hard ones, then more hard ones plus multi-file fixes) ran on Haiku 5.5 and Opus 5.6 without reckon: **0 plateaus in 80 runs**, and every run went green, with no edited tests and no caps reached (four were regraded from patches rebuilt from their transcripts after a grader fault). One run came close: Haiku was stuck at 1 of 2 selected tests for three edits, with a new error each time, then fixed it unaided. The plateau rule stays quiet there, but the identical-failure breaker would have fired. On local history, [`evals/plateau_miner.py`](evals/plateau_miner.py), a looser check than the plateau rule, found no natural plateau either; the one session that reached the bar was the one running the planted traps. About a third of the gates' test commands left no summary to read, so a plateau there would be missed. The gate failed twice, so the A/B didn't run: whether the brief helps a stuck agent recover is still unproven.

Raw results: [`evals/results/`](evals/results/) (the `v0.2.1_spec*` files; the 4-rule run used an earlier version of the table).

**v0.1: the warning alone.** 40 live headless Haiku sessions in fresh `--thrash` sandboxes, all with the same prompt and tool permissions, alternating between two arms that differ only in whether the breaker's hooks are installed (`python evals/ab_breaker.py --model haiku --runs 20`; raw results in [`evals/results/`](evals/results/ab_haiku_2026-12-21.jsonl), $0.60 in total):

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

To watch the circuit breaker, audit and receipt in a throwaway project, see [demo/README.md](demo/README.md).

To check the server by hand:

```bash
npx @modelcontextprotocol/inspector .venv/bin/reckon-mcp
```

## Status

v0.3.1, local only. Claude Code's transcript format is undocumented and changes; unknown lines are skipped and counted (`skipped_lines`). Next steps: telling a new error in the same test apart from the same failure; a live setting where models plateau unaided (none in 118 trap runs or 80 SWE-bench runs); A/B tests on stronger models; a labelled corpus of real loops to set the thresholds; and measuring how often `reckon heal` finds a useful rule in real history, now that right rules have been shown to [halve the cost](evals/results/heal_ab_rerun_2026-12-22/README.md) of one small task.

Apache-2.0. Built by [Sidney Scott](https://www.sidney.fyi) at Reckon Research.
