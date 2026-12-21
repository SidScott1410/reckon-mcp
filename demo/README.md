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

`demo/replay.py` runs for about 14 seconds. It runs the sandbox's failing tests three times for real and pipes each attempt through the real `reckon-hook`, which trips on the third. Then it calls `audit_agent_trajectory`, applies the real fix to `calculator.py`, reruns the tests (they pass) and prints the Stop receipt. It resets `calculator.py` from git first, so you can run it again. **The agent's turns are scripted and priced at the synthetic $0.07004 per turn. No model runs, and the first line on screen says so.**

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
