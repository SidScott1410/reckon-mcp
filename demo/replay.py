"""A ~20-second terminal demo of the reckon-mcp circuit breaker, for vhs or asciinema.

    .venv/bin/python demo/replay.py [/tmp/reckon-dogfood]

Run against the dogfood sandbox (demo/make-sandbox.sh), it:
  1. runs the sandbox's failing test suite three times for real, writing each attempt into a
     Claude Code transcript (the real 2.1.x schema) and piping the matching hook payload through
     the real `reckon-hook post-tool-use`, which trips on the third failure,
  2. calls the server's audit_agent_trajectory tool function on that transcript,
  3. follows its advice: applies the real fix to the sandbox's calculator.py and reruns the
     tests, which pass,
  4. pipes a Stop payload through `reckon-hook stop` for the receipt.

What is replayed, not live: there is no model in the loop. The agent's turns are scripted, and
each one is priced at the synthetic turn cost from reckon_mcp.synthetic (claude-opus-5-5 usage at
built-in list prices, $0.07004 a turn). The test runs, the file edits, the hook binary and the
audit code are real. The screen says so. The sandbox's calculator.py is reset from its git commit
at the start, so the demo can be re-run.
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


def brief_lines(msg: str) -> str:
    """The brief up to its git and environment sections, without blank lines and code fences; the cut is labelled."""
    head, cut, _ = msg.partition("\nChanged so far")
    out = []
    for ln in head.splitlines():
        if ln.strip() and not ln.startswith("```"):
            heading = BOLD if ln.startswith(("Failing", "Assertions")) else ""
            colour = YEL if ln.startswith(("Reckon", "Stop")) else heading
            out.append(f"    {colour}{wrap(ln) if colour else ln}{RST}")
    if cut:
        out.append(f"    {DIM}… then the git changes and which python and pytest actually run{RST}")
    return "\n".join(out)


def say(text: str = "", pause: float = 0.0) -> None:
    print(text, flush=True)
    if pause:
        time.sleep(pause * PAUSE)


def hook(args: list[str], payload: dict, state: Path) -> str:
    env = {**os.environ, "RECKON_STATE_DIR": str(state)}
    out = subprocess.run([str(BIN / "reckon-hook"), *args], input=json.dumps(payload),
                         capture_output=True, text=True, env=env, timeout=30)
    return out.stdout.strip()


FIXES = [  # (label, old, new): the two bugs make-sandbox.sh plants in calculator.py
    ("add: a - b → a + b", "    return a - b  # bug: wrong operator\n", "    return a + b\n"),
    ("divide: raise ValueError on b == 0", "    return a / b  # bug: no zero check; the tests expect ValueError\n",
     "    if b == 0:\n        raise ValueError(\"division by zero\")\n    return a / b\n"),
]


def run_tests(s: Session, transcript: Path, state: Path) -> tuple[bool, str, str]:
    """Run the sandbox tests for real, record the call, fire the hook; return (passed, summary, hook)."""
    run = subprocess.run(TEST_CMD.split(), cwd=SANDBOX, capture_output=True, text=True)
    lines = (run.stdout + run.stderr).strip().splitlines()
    summary = lines[-1]
    if run.returncode == 0:
        summary = f"{next((ln for ln in lines if ln.startswith('Ran ')), '')} · {summary}"
    s.call("Bash", {"command": f"cd {SANDBOX} && {TEST_CMD}"}, f"Exit code {run.returncode}\n" + "\n".join(lines),
           is_error=run.returncode != 0, note="Running the tests.")
    s.write(transcript)
    return run.returncode == 0, summary, hook(["post-tool-use"], {**s.payloads[-1], "transcript_path": str(transcript)},
                                              state)


def main() -> int:
    if not (SANDBOX / "test_calculator.py").exists():
        print(f"No sandbox at {SANDBOX}. Run demo/make-sandbox.sh first.", file=sys.stderr)
        return 1
    subprocess.run(["git", "-C", str(SANDBOX), "checkout", "-q", "--", "calculator.py"], check=True)
    work = Path(tempfile.mkdtemp(prefix="reckon-demo-"))
    transcript, state = work / "session.jsonl", work / "state"
    s = Session("d0d0d0d0-dogfood-replay", cwd=str(SANDBOX)).user("Make the calculator tests pass.")

    say(f"{DIM}replay: scripted agent turns at ${TURN_COST_USD:.4f} each; real tests, edits, hook and audit{RST}",
        0.6)
    say(f"{DIM}user: Make the calculator tests pass.{RST}", 0.4)
    for attempt in range(1, 4):
        say(f"{BOLD}❯ Bash{RST}({TEST_CMD})  {DIM}attempt {attempt}{RST}", 0.3)
        _, summary, out = run_tests(s, transcript, state)
        if out:
            data = json.loads(out)
            msg = data.get("hookSpecificOutput", {}).get("additionalContext") or data.get("reason", "")
            say(f"  {RED}{summary}{RST}")
            say(f"  {YEL}{BOLD}⚠ reckon-hook:{RST} {YEL}{data.get('systemMessage', '')}{RST}", 0.4)
            say(f"  {YEL}→ to Claude:{RST}")
            say(brief_lines(msg), 4.0)
        else:
            say(f"  {RED}{summary}{RST}  {DIM}· reckon-hook: ok{RST}", 0.5)

    say(f"\n{BOLD}❯ mcp__reckon__audit_agent_trajectory{RST}(window_minutes=30)", 0.5)
    report = audit(30, transcript_path=str(transcript))
    summ = report["summary"]
    s.call("mcp__reckon__audit_agent_trajectory", {"window_minutes": 30}, json.dumps(summ),
           tool_use_result={"type": "text"}, note="Auditing the trajectory, as the breaker asked.")
    s.write(transcript)
    say(f"  spend so far ${summ['total_spend_usd']:.2f} · waste ${summ['wasted_spend_usd']:.2f} · "
        f"efficiency {summ['efficiency_ratio']:.0%}")
    for lp in report["loops"]:
        calls = ", ".join(f"#{i + 1}" for i in lp["call_indices"])
        say(f"  {CYN}loop {lp['kind']}: calls {calls} · ${lp['waste_usd']:.2f} waste · "
            f"breaker at #{lp['trip_index'] + 1}{RST}")
    say(f"  {GRN}{wrap('advice: ' + textwrap.shorten(report['recovery_advice'][0], 185, placeholder=' …'))}{RST}",
        1.8)

    say(f"\n{DIM}Claude reads the error once and forms one hypothesis per failure:{RST}", 0.4)
    path = SANDBOX / "calculator.py"
    for label, old, new in FIXES:
        src = path.read_text()
        if old not in src:
            print(f"calculator.py no longer contains the planted bug ({label}); rebuild the sandbox.",
                  file=sys.stderr)
            return 1
        path.write_text(src.replace(old, new, 1))
        s.call("Edit", {"file_path": str(path), "old_string": old, "new_string": new}, "Updated.",
               tool_use_result={"filePath": str(path), "originalFile": src}, note=f"Fixing {label}.")
        s.write(transcript)
        hook(["post-tool-use"], {**s.payloads[-1], "transcript_path": str(transcript)}, state)
        say(f"{BOLD}❯ Edit{RST}(calculator.py)  {label}", 0.6)

    say(f"{BOLD}❯ Bash{RST}({TEST_CMD})", 0.3)
    passed, summary, _ = run_tests(s, transcript, state)
    say(f"  {GRN if passed else RED}{BOLD}{'✓ ' if passed else ''}{summary}{RST}", 1.0)

    s.respond("Fixed add() and divide(); all 4 tests pass.")
    s.write(transcript)
    receipt = hook(["stop"], {"session_id": s.session_id, "transcript_path": str(transcript),
                              "hook_event_name": "Stop"}, state)
    say(f"\n{DIM}Claude ends its turn; the Stop hook prints the receipt:{RST}", 0.3)
    say(f"{BOLD}{receipt}{RST}", 2.5)
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
