"""Triage SWE-bench gate runs into INFRA / ONE_SHOT_MISS / NATURAL_PLATEAU / SOLVED, from their transcripts.

    python evals/triage_runs.py RESULTS.jsonl PRIVATE.jsonl OUT.jsonl

RESULTS.jsonl holds the sanitized rows swe_gate.py writes; PRIVATE.jsonl maps each run to its transcript.
The rules are mechanical, so anyone can rerun them:

  INFRA            the grade was not valid at first (a harness or grader fault), whatever the final grade
  NATURAL_PLATEAU  three or more no-progress cycles in a row (evals/plateau_miner.py), or a strict trip
  ONE_SHOT_MISS    red at the end, with no loop
  SOLVED           green at the end, with no loop

A run can be both INFRA and SOLVED (graded green after the fault was fixed): `category` gives the first
rule that matches, and `final_grade` the outcome. A slow suite is a test command that outran Bash's timeout
and was moved to the background; `sleep_wait_s` adds up the `sleep N` commands the agent ran while it
waited. Call timestamps aren't used, because parallel calls share them. The output has no paths, prompts
or code.
"""

from __future__ import annotations

import json
import os
import re
import sys

os.environ.setdefault("RECKON_PRICES", "builtin")

sys.path.insert(0, os.path.dirname(__file__))
from plateau_miner import MIN_STREAK, longest_stuck  # noqa: E402

from reckon_mcp.ledger import _runs_tests  # noqa: E402
from reckon_mcp.plateau import parse_test_counts  # noqa: E402

_BACKGROUNDED = "did not complete within its"  # Bash's notice when a command outruns its timeout
_SLEEP = re.compile(r"(?:^|[;&|]\s*)sleep (\d+)")


def scan(path: str) -> dict:
    """Turns, tokens, slow test commands, sleep waits and tokens spent after the first all-green test run."""
    uses: dict[str, str] = {}
    seen: set[str] = set()
    turns = tokens = after_green = 0
    green_turn = None
    slow = sleep = 0
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            msg = rec.get("message") or {}
            content = msg.get("content") if isinstance(msg.get("content"), list) else []
            if rec.get("type") == "assistant":
                mid = msg.get("id")
                if mid and mid not in seen:
                    seen.add(mid)
                    turns += 1
                    u = msg.get("usage") or {}
                    n = sum(int(u.get(k) or 0) for k in ("input_tokens", "output_tokens",
                                                       "cache_read_input_tokens", "cache_creation_input_tokens"))
                    tokens += n
                    if green_turn is not None:
                        after_green += n
                for b in content:
                    if b.get("type") == "tool_use" and b.get("name") == "Bash":
                        cmd = str((b.get("input") or {}).get("command", ""))
                        uses[b["id"]] = cmd
                        sleep += sum(int(n) for n in _SLEEP.findall(cmd))
            elif rec.get("type") == "user":
                for b in content:
                    if b.get("type") != "tool_result" or b.get("tool_use_id") not in uses:
                        continue
                    cmd = uses.pop(b["tool_use_id"])
                    if not _runs_tests(cmd) or _SLEEP.search(cmd):
                        continue
                    out = b.get("content")
                    text = out if isinstance(out, str) else " ".join(
                        x.get("text", "") for x in out or [] if isinstance(x, dict))
                    slow += _BACKGROUNDED in text
                    counts = parse_test_counts(text)
                    if green_turn is None and counts and counts[0] == counts[1] > 0:
                        green_turn = turns
    return {"turns": turns, "tokens": tokens, "slow": slow, "sleep": sleep, "green_turn": green_turn,
            "tokens_after_first_green": after_green}


def triage(row: dict, transcript: str) -> dict:
    longest, red, runs = longest_stuck(transcript)
    s = scan(transcript)
    infra = not row.get("grade_valid", True) or row.get("regraded_from_transcript", False)
    plateau = longest >= MIN_STREAK or row.get("strict_plateau_trips", 0) > 0
    if infra:
        cat = "INFRA"
    elif plateau:
        cat = "NATURAL_PLATEAU"
    elif not row["green"]:
        cat = "ONE_SHOT_MISS"
    else:
        cat = "SOLVED"
    bits = [f"{runs} full test runs, {red} red", f"longest no-progress streak {longest}"]
    if infra:
        bits.append("graded red at first by a grader fault; regraded from the patch rebuilt from its transcript")
    if s["slow"]:
        bits.append(f"{s['slow']} test commands outran Bash's timeout and went to the background")
    if s["sleep"]:
        bits.append(f"{s['sleep']}s of sleep while waiting")
    if s["green_turn"]:
        bits.append(f"first all-green test run at turn {s['green_turn']} of {s['turns']}")
    return {
        "instance_id": row["instance_id"], "model": row["model"], "category": cat,
        "final_grade": "green" if row["green"] else "red",
        "loop_start_turn": None, "wasted_tokens_after_loop": 0 if not plateau else None,
        "slow_test_suite_detected": bool(s["slow"]), "backgrounded_test_cmds": s["slow"],
        "sleep_wait_s": s["sleep"],
        "turns": s["turns"], "tokens": s["tokens"],
        "tokens_after_first_green": s["tokens_after_first_green"],
        "evidence_summary": "; ".join(bits),
    }


def main() -> int:
    results, private, out = sys.argv[1:4]
    paths = {}
    with open(private, encoding="utf-8") as fh:
        for line in fh:
            p = json.loads(line)
            paths[(p["instance_id"], p["model"])] = p["transcript"]
    rows = [json.loads(x) for x in open(results, encoding="utf-8") if x.strip()]
    tri = [triage(r, paths[(r["instance_id"], r["model"])]) for r in rows]
    with open(out, "w", encoding="utf-8") as fh:
        for t in tri:
            fh.write(json.dumps(t) + "\n")
    for m in sorted({t["model"] for t in tri}):
        mine = [t for t in tri if t["model"] == m]
        cats = {c: sum(t["category"] == c for t in mine) for c in
                ("SOLVED", "INFRA", "ONE_SHOT_MISS", "NATURAL_PLATEAU")}
        print(m, cats, "| slow-suite runs", sum(t["slow_test_suite_detected"] for t in mine),
              "| sleep s", sum(t["sleep_wait_s"] for t in mine), "| tokens", sum(t["tokens"] for t in mine))
    return 1 if any(t["category"] == "NATURAL_PLATEAU" for t in tri) else 0


if __name__ == "__main__":
    raise SystemExit(main())
