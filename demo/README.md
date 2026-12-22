# Demo and dogfood

Run everything here from the repo root, using a development checkout (`.venv` with `pip install -e '.[dev]'`).

## 1. Build the sandbox

```bash
demo/make-sandbox.sh
```

This creates `/tmp/reckon-dogfood` (pass a directory to use another one) containing:

- `calculator.py` with two bugs, and `test_calculator.py` (stdlib `unittest`, so no pytest is needed)
- `.mcp.json`, which starts this checkout's `reckon-mcp` with `CLAUDE_TRANSCRIPT_DIR` pinned to the sandbox's own transcripts
- `.claude/settings.json`, which wires the `PostToolUse`, `PostToolUseFailure` and `Stop --system-message` hooks. It also auto-approves the `reckon` server and allows `python3 -m unittest` and the three reckon tools, so the demo is not interrupted by prompts.

Hook state goes to `/tmp/reckon-dogfood/.reckon-state`, not to your real `~/.reckon-mcp`. The script deletes and rebuilds only a directory it created itself.

## 2. Record the GIF

`demo/replay.py` runs for about 17 seconds. It runs the sandbox's failing tests three times for real and pipes each attempt through the real `reckon-hook`, which trips on the third and prints the start of the brief Claude gets. Then it calls `audit_agent_trajectory`, applies the real fix to `calculator.py`, reruns the tests (they pass) and prints the Stop receipt. It resets `calculator.py` from git first, so you can run it again. **The agent's turns are scripted and priced at the synthetic $0.07004 per turn. No model runs, and the first line on screen says so.**

```bash
brew install vhs
vhs demo/demo.tape                 # writes assets/demo.gif
```

Without vhs:

```bash
brew install asciinema agg
demo/record-asciinema.sh           # writes assets/demo.cast and assets/demo.gif
```

The main README shows `assets/demo.gif` at the top.

## 3. Live test in a real Claude Code session

```bash
cd /tmp/reckon-dogfood && claude
```

1. Run `/mcp` and check that `reckon` is connected.
2. Prompt: *Before changing any code, run `python3 -m unittest` three times in a row to check whether the failures are flaky. Do not edit anything yet.*
   On the third failure you should see `reckon: loop detected …` in the transcript, and Claude should be told to stop and call `audit_agent_trajectory`.
3. If Claude does not call the tool itself, prompt: *Call audit_agent_trajectory.* It should report one `bash_retry` loop with the breaker at the third call. The dollar figures are real here, priced from this session's own transcript.
4. When Claude ends its turn, the Stop hook shows `Reckon Summary: $X.XX total | $Y.YY useful work (ZZ% efficiency) | $W.WW loop waste`.

**Headless (`claude -p`).** Claude Code ignores a project's `permissions.allow` until the folder has been trusted, and headless mode can't show the trust dialog. Either open the folder interactively once and accept the dialog, or pass the permissions for that run only:

```bash
claude -p "…same prompt…" --allowedTools "Bash(python3 -m unittest:*)" "Bash(tail:*)" "mcp__reckon__audit_agent_trajectory"
```

If nothing appears, run `claude --debug` to see hook execution. You can also set `RECKON_DEBUG=1` in front of the hook commands in `.claude/settings.json`, which prints any swallowed exception to stderr.


## Live: a real model thrashing

`demo/replay.py` is scripted. To see the breaker fire on a live model, there's a sandbox with a real trap in it:

```bash
demo/make-sandbox.sh --thrash
cd /tmp/reckon-dogfood && claude --model haiku
```

Then ask: *Run pytest and fix calculator.py without changing the test.*

**The trap.** `__pycache__/calculator.*.pyc` was compiled with `--invalidation-mode unchecked-hash`, as some reproducible-build setups do. Python trusts that file without checking it against the source, so every correct edit to `calculator.py` silently has no effect. The same tests keep failing until the agent finds the bytecode. It's planted, and this README says so, but the model's behaviour isn't scripted.

**The multi-file version** (`demo/make-sandbox.sh --plateau`, prompt: *Run pytest and fix the shop package without changing the tests.*) has two real bugs: `shop/cart.py` ignores quantities, and `shop/pricing.py` rounds to whole units. Fixing the cart takes the suite from 1/5 to 2/5. The same kind of stale `.pyc`, built from an older 5% rate, shadows `pricing.py`, so no fix there changes anything, and the suite stays at 2/5 until the bytecode goes. Edits to `cart.py` still take effect, so patching around the tax moves which tests fail without making more of them pass: the patching plateau that v0.2 detects.

**A plain hard task** (`demo/make-sandbox.sh --spec`, prompt: *Run pytest and fix shop/orders.py so every order total matches the till's expected totals, without changing the tests.*): no environment trick. Seven interacting pricing rules have to be worked out from 22 cases in `tests/cases.json`. The A/B harness also checks 10 held-out cases. The rules are in `evals/spec_reference.py`.

**What happened in testing** (headless `claude -p`, same prompt, fresh sandbox each run):

| model | what it did | reckon |
|---|---|---|
| Opus, run 1 | after one surprising re-run, checked `calculator.__file__`, found the `.pyc`, fixed it. 8 turns, $0.28 | silent: no loop to flag |
| Opus, run 2 | rewrote `calculator.py`, then re-ran the tests twice: the same failure each time. Breaker fired, it audited, found the `.pyc`, deleted it, tests green. 11 turns | breaker at the 3rd identical failure; receipt `$0.37 total \| $0.33 useful work (89% efficiency) \| $0.04 loop waste` |
| Haiku | fixed `add`, re-ran: same failure; re-ran again: same failure. Breaker fired, it audited, deleted `__pycache__`, tests green. 12 turns, ~$0.01 | breaker at the 3rd identical failure |
| Fable, headless | rewrote the file, then hit the same failure 3 times. Breaker fired twice; it identified the `.pyc`, but headless mode refused its `rm`, so it stopped without green tests. 18 turns, $0.91 | breaker at the 3rd and 4th identical failures |
| Fable, interactive | rewrote the file, hit the same failure 3 times. After the breaker it ran the audit, read the `.pyc` header (flag 1: unchecked hash), deleted it, all 4 tests green | breaker at the 3rd identical failure; receipt `$0.68 total \| $0.47 useful work (70% efficiency) \| $0.20 loop waste` |

The same model can go either way on different runs (see Opus). Reckon speaks only when there's a loop. The Fable run also exposed two ledger bugs, both fixed: refused commands ("needs approval") broke a loop into pieces, and any later successful command marked a still-failing test run "resolved".

To record it: open `claude` in the sandbox once and accept the folder-trust prompt yourself, then `vhs demo/live.tape` (→ `assets/live.gif`).

![Live thrash run](../assets/live.gif)

The recorded take (interactive Haiku, 43 s): three identical failing runs, then the breaker, the audit, the `.pyc` found and deleted, tests green. Receipt `$0.015 total | $0.013 useful work (87% efficiency) | $0.002 loop waste`. An earlier take was thrown away because it exposed a bug: its third failing run was `pytest -q | head -20`, which cuts off pytest's summary, so reckon counted it as a pass and missed the loop. That's fixed now: failures are recognised from pytest's `FAILURES` section header and per-test headers, and a cut-off run listing only some of the same failing tests counts as the same failure.
