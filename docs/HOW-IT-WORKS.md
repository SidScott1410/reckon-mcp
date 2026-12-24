# How reckon-mcp works

The rules, the brief, delegation, spend accounting and fallbacks in full. Start with the [README](../README.md) for the overview. The test results are in [EVIDENCE.md](EVIDENCE.md).

## Loop recovery

Two rules, run in a `PostToolUse` hook after every tool call:

- **The same failure, three times.** The same error line, or the same set of failing tests, whatever the command.
- **A patching plateau.** Three edit-and-check cycles in a row on the same few files without one more test passing. Each run can fail *differently*, so no two failures match; the pass count is what doesn't move. When the agent checks its work some other way (`python3 probe.py`, `python3 -c ...`), there's no pass count to read, so the hook re-runs the agent's *own* last test command and counts it itself (a **shadow run**). Only edits inside the project count as patching: scratch scripts elsewhere are the agent working the problem out.

And one opt-in check at the end of a turn, in the `Stop` hook (`RECKON_RED_STOP=1`):

- **Stopping on a red suite.** If the agent's own test command still fails when it tries to stop, the hook holds the stop once, with every failing case side by side, and tells it not to edit the tests or hard-code values. If it was only asked to look, or is sure it can't be done, it says so and stops. It's off by default because a pre-registered A/B found no effect ([results](EVIDENCE.md#does-the-breaker-change-outcomes-ab-tests)), and Claude Code shows any Stop block to the user as "stop hook problem".

And one opt-in budget for a session nobody is watching (`RECKON_AUTONOMY_BUDGET_USD=4`), for work that has no tests:

- **Is the money still buying anything?** At every checkpoint (a quarter of the budget, or `RECKON_TRANCHE_USD`), the hook scores what the last stretch left behind: new lines still in place, new files and functions, fewer `ruff`/`mypy`/`tsc` findings. Undone edits, repeated reads, repeated commands and a check that keeps failing the same way count against it. New code counts only if the project uses it: the hook follows imports, calls and entry points from what was there before the session ([`reachability.py`](../src/reckon_mcp/reachability.py)), so a script, function or class that nothing leads to scores nothing until something does, and neither does running it. Editing one file over and over, with most of it overwritten again and no function more to show, scores nothing either. If a stretch bought nothing, Claude is asked to change course or wrap up. If the next one buys nothing either, Claude gets a stronger warning. The hook ends the session only if both stretches left nothing behind and over half of their cost was churn: repeats, reversals, throwaway scripts. Looking at new things never ends a session; only the full budget does. At the full budget, Claude gets three more calls to wrap up.

It checks that new code is connected, not that it is right: an agent that keeps adding code nobody asked for, and imports it, scores well, and only the budget stops that. Python is read down to methods, JavaScript and TypeScript file by file; other languages, and new projects with no older code, fall back to what the session itself runs and mentions. When the session runs tests, the score is off and only the budget applies. Subagents' spending isn't counted. After a *failed* tool call, Claude Code 2.1.354 ignores the hook's order to stop, so the session ends at the next call that succeeds. It passes [fourteen scripted sessions](../evals/budget_autonomy_eval.py), written by the rule's author. Its [first live test](../evals/results/budget_autonomy_2026-12-22/README.md) couldn't show whether it helps: Opus mostly gave up on impossible tasks by itself. In the two gated runs that did waste money, the gate said nothing. The scoring has since been changed. [Replayed offline](../evals/results/reachability_replay_2026-12-23/README.md), it ends all three runs that wasted money and none of 74 that did real work. It hasn't been tested live again.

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

  See [the A/B tests](EVIDENCE.md#does-the-breaker-change-outcomes-ab-tests).

It also prices every turn, splits spend into useful work and loop waste, and prints a receipt when Claude stops:

```
$ reckon-hook stop < hook.json
Reckon Summary: $0.77 total | $0.42 useful work (55% efficiency) | $0.35 loop waste
```

One local MCP server plus two Claude Code hooks, built from three small open-source primitives:

| primitive | what reckon-mcp uses from it | installed how |
|---|---|---|
| [agent-cost](https://github.com/SidScott1410/agent-cost) | its outcome classification (a token is useful unless the trace shows otherwise), its transcript parsing (merge records by `message.id`), its cache-write pricing | not needed at runtime |
| [tokenprice](https://github.com/SidScott1410/tokenprice) | per-model prices with a source URL and read time on every row | optional, from GitHub; a snapshot of its first-party Anthropic rows ships built in |
| [berth-placement](https://pypi.org/project/berth-placement/) | roofline estimator, accelerator fleet and model priors | hard dependency (on PyPI, stdlib only); vendored fallback |

## reckon report: your own totals

`uvx --from reckon-runtime reckon report` (or just `reckon report` once installed) adds up every past Claude Code session on your machine: spend, tool calls, and the loops the ledger finds. The numbers below are made up:

```
$ uvx --from reckon-runtime reckon report
reckon report: 40 sessions on 18 days, 5,210 tool calls

  Spend            $212.40  at API list prices, which subscriptions don't pay
  Spent in loops   $6.37  3.0% of spend
  Loops            9  in 7 of 40 sessions
  Longest loop     6 calls
  Avoidable        $2.10  spent after the loop was already clear
  ...
```

**It is private by construction.** It sends nothing and writes no files. `reckon report --json` prints the same totals for you to read. The output is a fixed list of counts, dollars, loop kinds and Claude model names: no prompts, code, commands, paths, project names, session ids or dates. A model name that isn't in reckon's own price list shows as `other`. The tests plant a marker in the session's text fields and check that none of it comes out.

**Sharing is optional, and you do it yourself.** To help measure how often real sessions loop, run the report with `--json`, read all of it, then email it to sidney@reckonresearch.com. reckon never opens your mail or sends anything. The totals don't say who you are, but your email address might.

What it counts:

- **Each reply once.** A resumed or forked session's file repeats the earlier one, sometimes with its usage zeroed.
- **Subagents too.** Their spend and loops belong to the session that started them.
- **Not temp folders.** Sessions run under `/tmp` and the like are left out, and the report says how many. `--include-temp` adds them.
- **Only what Claude Code kept.** It deletes old transcripts, so "all history" may be the last few weeks. `--days N` narrows it further.

Loops come from the same fixed rules as [the ledger](#how-spend-is-classified): they miss some, and can mistake a deliberate repeat for a loop. Sessions where reckon's hooks were running are counted separately, because the breaker shortens loops.

## Stretch: delegate bounded work to a cheaper model

> **Tested on 30 SWE-bench tasks, with one gap.** Sent through the Stretcher, all 30 were solved for $1.82. Opus alone also solved all 30, for $17.13. That is "within 1 task of Opus on 30 tasks", not proof of equal reliability.
>
> **Opus now delegates by itself, for a smaller saving.** At first it delegated 0 of 10 tasks, then 1 of 10. Now the rule is in the server's instructions, which reach every session: delegate on the first turn, with no exception for small fixes, and don't redo a fix that passed. In headless runs with nothing else added, it delegated 14 of 15 bounded tasks and solved all 15, as Opus alone did. It cost 14% less on 5 new tasks and 22% less on the 10 from the test before. It kept all 6 security, design and unclear tasks. These are small numbers, all on public bugs with a named failing test. Results: [latest](../evals/results/delegation_probe2_2026-12-22/README.md), [the one before](../evals/results/delegation_probe_2026-12-22/README.md), [the 30-task test](../evals/results/stretcher_ab_2026-12-22/README.md). Protocols: [latest](../evals/registrations/2026-12-22_delegation_probe2.md), [before](../evals/registrations/2026-12-22_delegation_probe.md), [30 tasks](../evals/registrations/2026-12-22_stretcher_protocol.md).

`stretch_delegate` reads the task with a fixed set of rules ([router.py](../src/reckon_mcp/router.py)). Work with a check, such as a failing test, a traceback or a lint error, starts on Haiku. Three or more files, or nothing to check with, starts on Sonnet. Requests that sound like security work, design or guesswork are handed straight back.

> **Don't rely on that last rule to protect sensitive code.** It looks for words such as "XSS", "password" near "environment", or "redesign", so work that doesn't use them gets through. A request to stop any logged-in account from using an admin export, with a failing test named, starts on Haiku. The skill tells Claude to keep security, design and unclear work for itself. In a small test it kept all 6 such tasks while delegating 14 of 15 others. Six tasks can't show that mistakes are rare. Keep those tasks out of `stretch_delegate`, and review its diff as you would anyone's.

**Opus writes one sentence; the server writes the rest.** The worker's prompt is packed from the checkout by fixed rules ([context_packer.py](../src/reckon_mcp/context_packer.py)): the user's own request, the failing tests with the fixtures they use, the end of each failure's output, and the signatures, docstrings and line numbers of the code involved, including the symbols the test imports. Python is read with `ast`; JavaScript, TypeScript, Go and Rust by their declarations. Only source files inside the repository are read, so an `.env` file never gets into a prompt. [Replayed](../evals/results/handover_replay_2026-12-23/README.md) on 14 recorded delegations, Opus writes 86% less (2,382 characters against 17,255), and the diff that comes back is 31% shorter with every changed line kept.

**What that does to the cost.** Set Claude Code's startup prompt aside, and Opus's share of the solo cost goes from 45% to a projected 15%. The startup itself, about $0.14 a session, is 36% of the solo cost of a small task, and Opus pays it with or without delegating. So a small task in a fresh session stays near 46% in total. No live run has measured this yet.

**The check runs before the work too.** Tests that already failed, and that the task doesn't name, aren't held against the worker. In the replay, that cleared both correct fixes that had been handed back over old failures. That needs both lists of failures to be complete, so they are used only if they agree with the test runner's own count ([testruns.py](../src/reckon_mcp/testruns.py)). If they can't be read, or the first run takes over 3 minutes, the check has to pass outright. If old failures are left and the task named no test, the status is `unverified`, and it says which tests to look at.

### The security gate

**The finished diff goes through a security gate**, because it shows what the request didn't say ([security_gate.py](../src/reckon_mcp/security_gate.py)). On a hit the status is `needs_review`, with each line and the reason, and no saving is counted. Three layers, no model:

1. **Where the change is.** Any edit to a file about sign-in, permissions, sessions, cookies, billing, payments or secrets, to `.env` files, CI workflows or Dockerfiles. Whole words count, so `author.py` and `permutations.py` don't. `RECKON_SENSITIVE_ALLOW="shop/billing/*"` in your environment leaves files out of this layer only.
2. **What the lines look like**, in any language: certificate checks turned off, SQL built from values, open CORS, removed checks, and so on.
3. **What Python code does.** Request data is followed through assignments to the file, query, address or command it reaches. Both sides of the change are analysed, so removing the check that made an old `open(path)` safe is flagged, and code that only moved isn't.

| Tested on | 0.5.0 | 0.6.0 |
|---|---|---|
| 40 risky changes, written by a model that hadn't seen the rules | 7 caught | **28 caught** |
| 40 ordinary changes from the same set | 1 flagged | 2 flagged |
| 28 more risky changes, by the gate's author in a separate session, committed before the new rules were written | 2 caught | **23 caught** |
| 28 ordinary changes from that set | 0 flagged | 0 flagged |
| 17 risky changes the new rules were written with | 1 caught | **16 caught** |
| 30 benchmark patches, all fine | 0 flagged | 1 flagged (`mark_safe` in Django) |

After the run on the first 40, some general rules were added for what it had missed. They now give 36, with no ordinary change flagged, but that is no longer an unseen test. The second set was scored once, after that, and no rule has been changed for it.

> **It finds known shapes.** What it still misses needs reasoning across functions, or about a check that ought to be there and isn't: a new admin route without a login check, a sort column that reaches SQL through a helper. It reads the code and never runs it, so a fault that only shows at runtime gets past too. Review the diff yourself: `solved` means that your check passed, not that the change is safe.

### The worker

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
- **How good it is:** replayed on [14 delegations](../evals/results/delegation_probe2_2026-12-22/README.md) that Opus made by itself, it adds up to $0.88 saved. The real figure was $1.15, and the receipt before this one claimed $4.16. Single tasks were off by up to $0.38, in both directions, so trust the total more than any one line.
- **Why it's still an estimate:** the cost on Opus alone is the worker's own tokens at Opus list prices. On two sets of benchmark tasks that Opus also ran, that came out 24% too high (40 tasks) and 23% too low (29 tasks), and 53% too high on 3 new ones.

None of this measures your plan's limits.

`RECKON_STRETCH_MODEL` changes the Haiku-tier model, and `RECKON_STRETCH_BASELINE` the model it's compared with. It needs a git repository, and macOS or Linux.

## Wiring notes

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

**Tested against real sessions for false positives.** *Latest sweep (v0.3.1):* 8 real sessions still on disk, 2,188 tool calls, $171.06, one alert. The agent had failed the same tests three times in a row, looked into it, and fixed them on the next run, so the alert was accurate but not needed. The same breaker would also have fired in 1 of the 80 [gate runs](../evals/registrations/2026-12-21_recovery_protocol.md), where one test kept failing for a new reason after each edit. The hook sees that as the same failure, so "zero false positives" no longer describes it. This sweep also replays each result whole; earlier ones, including the one below, gave the hook only its first 2,000 characters.

*Earlier sweep (v0.2.1):* every rule here had been run over the author's own Claude Code history: 18 sessions, 1,914 tool calls, $154.47 of spend (v0.2.1, plateau rule and hook included; at v0.1 the same sessions held 1,610 calls and $133.30). Each flag it raised was read by hand. Three changes came out of that: a screenshot re-rendered between reads (a read of changed content is not a repeat), three *different* errors in a row while the agent fixed them one by one (progress, not a loop), and read-before-write refusals after which the agent switched approach. After those fixes that sweep flagged nothing: no loops, $0.00 waste, no breaker trips. The three deliberate thrash sessions below are left out of that count. In them, every flag matches where the live breaker actually fired. Run the same sweep on your own history with `python evals/real_session_sweep.py`. It's local only, and it exits non-zero if it flags anything. These sessions contained no confirmed real loop, so that sweep showed few false alarms on that history. It doesn't measure how many real loops they catch. That comes from the eval, the tests and the live runs below.

**Live thrash runs.** The `--thrash` sandbox plants a real, disclosed trap: a stale `__pycache__/calculator.*.pyc` compiled with `unchecked-hash`, which Python trusts without checking it against the source, so every correct edit to `calculator.py` silently has no effect. Same prompt every time: *Run pytest and fix calculator.py without changing the test.* These are live, unscripted Claude Code sessions (headless `claude -p`):

| model | breaker | recovery | turns | cost | receipt |
|---|---|---|---|---|---|
| Opus | fired at the 3rd identical failure | audited, found the `.pyc`, deleted it, tests green | 11 | $0.37 | 89% efficiency, $0.04 loop waste |
| Haiku | fired at the 3rd identical failure | audited, deleted `__pycache__`, tests green | 12 | ~$0.01 | 86% efficiency, $0.002 loop waste |

![Live thrash run: Haiku loops, the breaker fires, it audits and recovers](../assets/live.gif)

<sub>A live, unscripted interactive session (Haiku, `vhs demo/live.tape`), shown in real time. Haiku fixes the code, but the stale `.pyc` keeps the tests failing. After the 3rd identical run the breaker fires, Haiku calls the audit, finds the bytecode, deletes it, and the tests pass. Receipt: `$0.015 total | $0.013 useful work (87% efficiency) | $0.002 loop waste`.</sub>

Results vary from run to run. In another run Opus found the `.pyc` after one surprising failure, and reckon correctly stayed silent. Fable tripped the breaker too. Headless, its `rm` of the `.pyc` was refused and it stopped without green tests; that run exposed two ledger bugs, now fixed. Interactive, it recovered: after the breaker fired at the 3rd identical failure, it audited, did one targeted check on the cached `.pyc` and got the tests green ($0.68 total, 70% efficiency, $0.20 loop waste). So did recording the GIF: a test run cut off by `| head` lost pytest's summary and counted as a pass, which hid a real loop. Failures are now recognised from the start of the output too. Full details and how to reproduce: [demo/README.md](../demo/README.md#live-a-real-model-thrashing).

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
