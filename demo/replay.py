"""A ~15-second terminal demo of the reckon-mcp circuit breaker, for vhs or asciinema.

    .venv/bin/python demo/replay.py [/tmp/reckon-dogfood]

Run against the dogfood sandbox (demo/make-sandbox.sh), it:
  1. runs the sandbox's failing test suite three times for real,
  2. writes each attempt into a Claude Code transcript (the real 2.1.x schema)
     and pipes the matching hook payload through the real `reckon-hook post-tool-use`,
     which trips on the third failure,
  3. calls the server's audit_agent_trajectory tool function on that transcript,
  4. pipes a Stop payload through `reckon-hook stop`.

What is replayed, not live: there is no model in the loop. The agent's turns are
scripted, and each one is priced at the synthetic turn cost from
reckon_mcp.synthetic (claude-opus-5-5 usage at built-in list prices, $0.07004 a turn).
The test runs, the hook binary and the audit code are the real ones. The screen says so.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path

os.environ.setdefault("RECKON_PRICES", "builtin")

from reckon_mcp.server import audit  # noqa: E402
from reckon_mcp.synthetic import TURN_COST_USD, Session  # noqa: E402

BIN = Path(sys.executable).parent
SANDBOX = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/reckon-dogfood")
TEST_CMD = "python3 -m unittest"
PAUSE = float(os.environ.get("DEMO_PAUSE", "1.0"))

DIM, BOLD, RED, YEL, GRN, CYN, RST = "\033[2m", "\033[1m", "\033[31m", "\033[33m", "\033[32m", "\033[36m", "\033[0m"


def wrap(text: str, indent: str = "    ", width: int = 104) -> str:
    """Wrap at word boundaries so the recording never splits a word across lines."""
    return textwrap.fill(text, width=width, subsequent_indent=indent, break_long_words=False,
                         break_on_hyphens=False)


def say(text: str = "", pause: float = 0.0) -> None:
    print(text, flush=True)
    if pause:
        time.sleep(pause * PAUSE)


def hook(args: list[str], payload: dict, state: Path) -> str:
    env = {**os.environ, "RECKON_STATE_DIR": str(state)}
    out = subprocess.run([str(BIN / "reckon-hook"), *args], input=json.dumps(payload),
                         capture_output=True, text=True, env=env, timeout=30)
    return out.stdout.strip()


def main() -> int:
    if not (SANDBOX / "test_calculator.py").exists():
        print(f"No sandbox at {SANDBOX}. Run demo/make-sandbox.sh first.", file=sys.stderr)
        return 1
    work = Path(tempfile.mkdtemp(prefix="reckon-demo-"))
    transcript, state = work / "session.jsonl", work / "state"
    s = Session("d0d0d0d0-dogfood-replay", cwd=str(SANDBOX)).user("Make the calculator tests pass.")

    say(f"{DIM}replay: scripted agent turns at ${TURN_COST_USD:.4f} each; real tests, real hook, real audit{RST}", 0.6)
    for attempt in range(1, 4):
        say(f"{BOLD}❯ Bash{RST}({TEST_CMD})  {DIM}attempt {attempt}{RST}", 0.3)
        run = subprocess.run(TEST_CMD.split(), cwd=SANDBOX, capture_output=True, text=True)
        tail = (run.stdout + run.stderr).strip().splitlines()[-1]
        say(f"  {RED}{tail}{RST}")
        s.call("Bash", {"command": f"cd {SANDBOX} && {TEST_CMD}"}, f"Exit code {run.returncode}\n{tail}",
               is_error=run.returncode != 0, note="Re-running the tests.")
        s.write(transcript)
        payload = {**s.payloads[-1], "transcript_path": str(transcript)}
        out = hook(["post-tool-use"], payload, state)
        if out:
            data = json.loads(out)
            msg = data.get("hookSpecificOutput", {}).get("additionalContext") or data.get("reason", "")
            say(f"  {YEL}{BOLD}⚠ reckon-hook:{RST} {YEL}{data.get('systemMessage', '')}{RST}", 0.4)
            say(f"  {YEL}{wrap('→ to Claude: ' + textwrap.shorten(msg, 190, placeholder=' …'))}{RST}", 1.6)
        else:
            say(f"  {DIM}reckon-hook: ok{RST}", 0.5)

    say(f"\n{BOLD}❯ mcp__reckon__audit_agent_trajectory{RST}(window_minutes=30)", 0.5)
    report = audit(30, transcript_path=str(transcript))
    summ = report["summary"]
    say(f"  spend so far ${summ['total_spend_usd']:.2f} · waste ${summ['wasted_spend_usd']:.2f} · "
        f"efficiency {summ['efficiency_ratio']:.0%}")
    for lp in report["loops"]:
        calls = ", ".join(f"#{i + 1}" for i in lp["call_indices"])
        say(f"  {CYN}loop {lp['kind']}: calls {calls} · ${lp['waste_usd']:.2f} waste · "
            f"breaker at #{lp['trip_index'] + 1}{RST}")
    say(f"  {GRN}{wrap('advice: ' + textwrap.shorten(report['recovery_advice'][0], 185, placeholder=' …'))}{RST}", 2.0)

    s.respond("Stopping to re-plan before touching calculator.py.")
    say(f"\n{DIM}Claude replies once more and ends its turn; the Stop hook prints the receipt:{RST}", 0.3)
    s.write(transcript)
    receipt = hook(["stop"], {"session_id": s.session_id, "transcript_path": str(transcript),
                              "hook_event_name": "Stop"}, state)
    say(f"\n{BOLD}{receipt}{RST}", 2.5)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
