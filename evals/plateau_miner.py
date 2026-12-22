"""Mine Claude Code history for plateaus with loose criteria that don't depend on reckon's own rule.

    python evals/plateau_miner.py [transcript_dir]       default: ~/.claude/projects

Per session, it reports the longest run of no-progress cycles: an edit followed by a full test run whose
total matches the last run's, which is still red and passes no more tests than the best so far. Unlike the
plateau rule, it has no file limit and no reset for reading the tests. Edits include scripts run through
Bash (a heredoc, `sed -i`, `python fix.py`), and test counts are read from the whole recorded output, not
the clipped copy in the ledger.

`red_chain` is a deliberate over-count that bounds what those rules could miss: the longest run of
consecutive red results, from any command or file read that shows a test summary, whatever the suite, with
or without an edit between them. A real plateau of N readable cycles always gives a red chain of at least N.
Results that show no summary (`unread`) are invisible to both measures, and are counted.

Local only, and it prints counts but no paths or content. It exits 0 if no session reaches MIN_STREAK, and
1 otherwise.
"""

from __future__ import annotations

import glob
import json
import os
import re
import sys

os.environ.setdefault("RECKON_PRICES", "builtin")

from reckon_mcp.ledger import _SELECTS_TESTS, _runs_tests, parse_transcript  # noqa: E402
from reckon_mcp.plateau import EDIT_TOOLS, parse_test_counts  # noqa: E402

MIN_STREAK = 3  # the same bar as PLATEAU_CYCLES


# loose on purpose: a script that might have changed the code counts as an edit
_SCRIPT_EDIT = re.compile(r"write_text|\.write\(|sed -i|<<|\bgit apply\b|\bpatch -|python3? (?!-m)\S*\.py\b|\btee\b")


def _full_outputs(path: str) -> dict[str, str]:
    """Every tool result's whole text, by tool call id."""
    out: dict[str, str] = {}
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            try:
                msg = json.loads(line).get("message")
            except (ValueError, AttributeError):
                continue
            for b in (msg.get("content") if isinstance(msg, dict) else None) or []:
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    c = b.get("content")
                    out[b.get("tool_use_id")] = c if isinstance(c, str) else "\n".join(
                        x.get("text", "") for x in c or [] if isinstance(x, dict))
    return out


def measure(path: str) -> dict:
    """longest (no-progress streak), red and runs (full-suite runs), red_chain, tests and unread (test commands)."""
    full = _full_outputs(path)
    edits = streak = longest = red = runs = chain = red_chain = tests = unread = 0
    best = total = None
    for c in parse_transcript(path).calls:
        if c.name in EDIT_TOOLS:
            edits += not c.is_error
            continue
        if c.name not in ("Bash", "Read"):
            continue
        cmd = str(c.input.get("command", "")) if c.name == "Bash" else ""
        is_test = bool(cmd) and _runs_tests(cmd)
        edits += bool(_SCRIPT_EDIT.search(re.sub(r"\S*runtests\.py", "", cmd)))
        counts = parse_test_counts(full.get(c.id, ""))
        if is_test and not c.refused:
            tests += 1
            unread += counts is None
        if not counts:
            continue
        passed, tot = counts
        chain = chain + 1 if passed < tot else 0
        red_chain = max(red_chain, chain)
        if not is_test or _SELECTS_TESTS.search(cmd):
            continue
        runs += 1
        red += passed < tot
        if edits and best is not None and tot == total and passed < tot and passed <= best:
            streak += 1
            longest = max(longest, streak)
        else:
            streak = 0
        if best is None or tot != total or passed > best:
            best = passed
        total, edits = tot, 0
    return {"longest": longest, "red": red, "runs": runs, "red_chain": red_chain, "tests": tests, "unread": unread}


def longest_stuck(path: str) -> tuple[int, int, int]:
    """(longest no-progress streak, red full-suite runs, full-suite runs) for one transcript."""
    m = measure(path)
    return m["longest"], m["red"], m["runs"]


def main() -> int:
    root = os.path.expanduser(sys.argv[1] if len(sys.argv) > 1 else "~/.claude/projects")
    files = glob.glob(os.path.join(root, "**", "*.jsonl"), recursive=True)
    rows = []
    for f in files:
        try:
            rows.append(measure(f))
        except Exception:  # noqa: BLE001, S112
            continue
    tested = [r for r in rows if r["runs"]]
    print(f"sessions {len(rows)} | with a full test run {len(tested)} | with 5+ red runs "
          f"{sum(r['red'] >= 5 for r in rows)}")
    for k in range(1, MIN_STREAK + 1):
        print(f"  longest no-progress streak >= {k}: {sum(r['longest'] >= k for r in rows)}")
    print(f"  over-count, red chain >= {MIN_STREAK}: {sum(r['red_chain'] >= MIN_STREAK for r in rows)}")
    print(f"  test commands {sum(r['tests'] for r in rows)}, no summary to read in "
          f"{sum(r['unread'] for r in rows)}")
    if tested:
        print(f"  95% upper bound on the plateau rate if none reach {MIN_STREAK}: "
              f"{1 - 0.05 ** (1 / len(tested)):.1%} of sessions that run tests")
    return 1 if any(r["longest"] >= MIN_STREAK for r in rows) else 0


if __name__ == "__main__":
    raise SystemExit(main())
