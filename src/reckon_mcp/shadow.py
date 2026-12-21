"""Shadow test runs: the hook measures progress itself when the agent checks its work some other way.

Models often iterate outside the test runner: edit, run a probe script of their own, edit again.
Nothing in that loop prints a pass count, so a rule that reads test-runner output sees nothing.
When the agent checks its work that way, the hook re-runs the agent's *own* most recent test
command and reads the pass count itself.

Guardrails, because this runs the user's tests from inside a hook:
  - only a command the agent itself ran in this session, re-run exactly (its test segment, without
    pipes or redirects), parsed with shlex and run without a shell
  - only after a source edit, and only when the agent then runs a check of its own
  - a hard timeout (RECKON_SHADOW_TIMEOUT, default 6 s); one timeout switches shadow runs off for the
    session, so a slow suite costs at most one wait
  - PYTHONDONTWRITEBYTECODE=1 and pytest's cache off, so a shadow run leaves no bytecode or cache
    behind (it must not "fix" a stale-bytecode problem the agent is meant to find)
  - RECKON_SHADOW_TESTS=0 turns it off entirely
"""
from __future__ import annotations

import os
import re
import shlex
import subprocess
import time
from pathlib import Path

from .plateau import parse_test_counts

DEFAULT_TIMEOUT = 6.0
_REDIRECT = re.compile(r"^\d?>&?\d*$|^\d?>>?$|^&>$")


def enabled() -> bool:
    return os.environ.get("RECKON_SHADOW_TESTS", "1").lower() not in ("0", "false", "no", "off")


def timeout() -> float:
    try:
        return float(os.environ.get("RECKON_SHADOW_TIMEOUT", DEFAULT_TIMEOUT))
    except ValueError:
        return DEFAULT_TIMEOUT


def test_command(cmd: str, root: str) -> tuple[list[str], str] | None:
    """(argv, directory) for the test-running part of an agent's command line, or None.

    `cd /p && FOO=1 python3 -m pytest -q 2>&1 | tail -30` -> (["python3", "-m", "pytest", "-q"], "/p").
    """
    from .ledger import _runs_tests

    directory = root
    for seg in re.split(r"&&|;|\|\||\n", cmd):
        seg = seg.split("|")[0].strip()
        try:
            words = shlex.split(seg)
        except ValueError:
            return None
        if not words:
            continue
        if words[0] == "cd" and len(words) == 2:
            directory = words[1] if words[1].startswith("/") else str(Path(directory or ".") / words[1])
            continue
        if _runs_tests(seg):
            argv = [w for w in words if not _REDIRECT.match(w)]
            env = [w for w in argv if re.match(r"^[A-Z_][A-Z0-9_]*=", w)]
            argv = argv[len(env):] if argv[:len(env)] == env else argv
            return (argv, directory) if argv and not any(c in seg for c in "`$(") else None
    return None


def run(argv: list[str], directory: str, limit: float | None = None) -> tuple[tuple[int, int] | None, str, float]:
    """Run the test command; (counts or None, output, seconds). Never raises."""
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1",
           "PYTEST_ADDOPTS": (os.environ.get("PYTEST_ADDOPTS", "") + " -p no:cacheprovider").strip()}
    t0 = time.monotonic()
    try:
        p = subprocess.run(argv, cwd=directory or None, env=env, capture_output=True, text=True,
                           timeout=limit or timeout(), stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return None, "", float("inf")
    except (OSError, ValueError):
        return None, "", time.monotonic() - t0
    out = f"{p.stdout}\n{p.stderr}"
    return parse_test_counts(out), out, time.monotonic() - t0
