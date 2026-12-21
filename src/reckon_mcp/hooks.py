"""Claude Code hooks: a circuit breaker on tool failures and a receipt at Stop.

    reckon-hook post-tool-use      register on PostToolUse and PostToolUseFailure
    reckon-hook stop               prints the one-line receipt
    reckon-hook stop --system-message
                                   the same line wrapped as {"systemMessage": ...},
                                   which Claude Code shows to the user (plain stdout
                                   from a Stop hook that exits 0 is not shown)

post-tool-use keeps a little state per session in sqlite (RECKON_STATE_DIR,
default ~/.reckon-mcp/) and reads only the new tail of the transcript on each
call, so the cost stays constant as the session grows.

The breaker trips when either holds:
  - 3 consecutive failing tool calls (RECKON_MAX_FAILURES). A success of a
    different tool does not reset the streak (Edit, fail, Edit, fail is the
    thrash pattern); a success of a tool that failed in the streak does.
  - more than $1.50 (RECKON_LOOP_USD) spent since the first unresolved
    failure: loop spend that no success has yet verified.

When it trips the hook tells Claude, in the format Claude Code feeds back to
the model: on PostToolUse, top-level {"decision": "block", "reason": ...}
(the tool already ran; the reason is shown to Claude next to its result); on
PostToolUseFailure, hookSpecificOutput.additionalContext. A systemMessage
tells the user as well.

Hooks must never break Claude Code: any bad input, missing transcript or
sqlite error is swallowed and the hook exits 0 with no output (fail open).
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import time
from pathlib import Path

from .ledger import (
    RepeatAllowance,
    allowance_covers,
    audit_file,
    format_receipt,
    masked_test_failure,
    requested_repeats,
    user_prompt_text,
)
from .pricing import usage_cost_usd

DEFAULT_MAX_FAILURES = 3
DEFAULT_LOOP_USD = 1.50


def state_dir() -> Path:
    return Path(os.environ.get("RECKON_STATE_DIR") or Path.home() / ".reckon-mcp")


def _max_failures() -> int:
    try:
        return int(os.environ.get("RECKON_MAX_FAILURES", DEFAULT_MAX_FAILURES))
    except ValueError:
        return DEFAULT_MAX_FAILURES


def _loop_usd() -> float:
    try:
        return float(os.environ.get("RECKON_LOOP_USD", DEFAULT_LOOP_USD))
    except ValueError:
        return DEFAULT_LOOP_USD


# ---------------------------------------------------------------- state


SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
  session_id TEXT PRIMARY KEY,
  transcript_path TEXT,
  offset INTEGER NOT NULL DEFAULT 0,
  total_usd REAL NOT NULL DEFAULT 0,
  loop_usd REAL NOT NULL DEFAULT 0,
  fail_streak INTEGER NOT NULL DEFAULT 0,
  failed_tools TEXT NOT NULL DEFAULT '[]',
  trips INTEGER NOT NULL DEFAULT 0,
  updated_at REAL
);
CREATE TABLE IF NOT EXISTS allowances (
  session_id TEXT PRIMARY KEY,
  remaining INTEGER NOT NULL,
  allowance TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS seen_messages (
  session_id TEXT NOT NULL,
  message_id TEXT NOT NULL,
  PRIMARY KEY (session_id, message_id)
);
"""


def connect() -> sqlite3.Connection:
    d = state_dir()
    d.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(d / "state.sqlite3", timeout=2.0)
    con.executescript(SCHEMA)
    return con


def _new_cost(con: sqlite3.Connection, sid: str, path: str | None, offset: int) -> tuple[float, int]:
    """Dollar cost of assistant messages appended since `offset`; returns (usd, new_offset).

    Also notes any new user prompt: each one replaces the session's repeat allowance.
    """
    if not path or not os.path.isfile(path):
        return 0.0, offset
    if os.path.getsize(path) < offset:  # transcript rewritten: start again
        offset = 0
    usd = 0.0
    with open(path, "rb") as f:
        f.seek(offset)
        data = f.read()
    end = data.rfind(b"\n")
    if end < 0:
        return 0.0, offset
    for raw in data[: end + 1].splitlines():
        try:
            rec = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        if not isinstance(rec, dict):
            continue
        if (prompt := user_prompt_text(rec)) is not None:
            _set_allowance(con, sid, requested_repeats(prompt))
            continue
        if rec.get("type") != "assistant":
            continue
        msg = rec.get("message") if isinstance(rec.get("message"), dict) else {}
        mid = msg.get("id") or rec.get("uuid")
        if not mid:
            continue
        cur = con.execute("INSERT OR IGNORE INTO seen_messages VALUES (?, ?)", (sid, mid))
        if cur.rowcount:  # first record of this API response; its copies repeat the usage
            usd += usage_cost_usd(msg.get("model"), msg.get("usage") or {}) or 0.0
    return usd, offset + end + 1


def _set_allowance(con: sqlite3.Connection, sid: str, allowance: RepeatAllowance | None) -> None:
    if allowance is None:
        con.execute("DELETE FROM allowances WHERE session_id = ?", (sid,))
    else:
        con.execute("INSERT OR REPLACE INTO allowances VALUES (?, ?, ?)",
                    (sid, allowance.count, allowance.model_dump_json()))


def _use_allowance(con: sqlite3.Connection, sid: str, payload: dict) -> bool:
    """True if this Bash call is one of the repeats the user asked for (and spends one of them)."""
    if payload.get("tool_name") != "Bash":
        return False
    row = con.execute("SELECT remaining, allowance FROM allowances WHERE session_id = ?", (sid,)).fetchone()
    if not row or row[0] <= 0:
        return False
    inp = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    if not allowance_covers(RepeatAllowance.model_validate_json(row[1]), str(inp.get("command", ""))):
        return False
    con.execute("UPDATE allowances SET remaining = remaining - 1 WHERE session_id = ?", (sid,))
    return True


def is_failure(payload: dict) -> bool:
    if payload.get("hook_event_name") == "PostToolUseFailure" or payload.get("error"):
        return True
    r = payload.get("tool_response")
    if payload.get("tool_name") == "Bash":
        inp = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
        out = (f"{r.get('stdout', '')}\n{r.get('stderr', '')}" if isinstance(r, dict)
               else r if isinstance(r, str) else "")
        if masked_test_failure(str(inp.get("command", "")), out):
            return True
    if isinstance(r, str):
        s = r.lstrip().lower()
        return s.startswith(("error", "exit code", "<tool_use_error>"))
    if isinstance(r, dict):
        if r.get("is_error") or r.get("isError") or r.get("error"):
            return True
        for k in ("exit_code", "exitCode", "returncode", "code"):
            v = r.get(k)
            if isinstance(v, int) and not isinstance(v, bool) and v != 0:
                return True
        if r.get("interrupted") is True:
            return True
    return False


def record_tool_use(payload: dict) -> dict:
    """Update session state; return {"tripped": bool, "message": str, ...}."""
    sid = str(payload.get("session_id") or "unknown")
    tool = str(payload.get("tool_name") or "?")
    failed = is_failure(payload)
    con = connect()
    try:
        with con:
            row = con.execute("SELECT transcript_path, offset, total_usd, loop_usd, fail_streak, failed_tools, "
                              "trips FROM sessions WHERE session_id = ?", (sid,)).fetchone()
            path = payload.get("transcript_path") or (row[0] if row else None)
            offset, total, loop, streak, ftools, trips = (row[1:] if row else (0, 0.0, 0.0, 0, "[]", 0))
            failed_tools = set(json.loads(ftools or "[]"))
            new_usd, offset = _new_cost(con, sid, path, int(offset))
            total += new_usd
            if _use_allowance(con, sid, payload):
                pass  # a repeat the user asked for: not a failure streak, and not loop spend
            elif failed:
                loop = new_usd if streak == 0 else loop + new_usd
                streak += 1
                failed_tools.add(tool)
            elif tool in failed_tools:
                streak, loop, failed_tools = 0, 0.0, set()
            elif streak:
                loop += new_usd
            limit_n, limit_usd = _max_failures(), _loop_usd()
            tripped = streak > 0 and (streak >= limit_n or loop > limit_usd) and (failed or loop > limit_usd)
            trips += int(tripped)
            con.execute(
                "INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(session_id) DO UPDATE SET "
                "transcript_path=excluded.transcript_path, offset=excluded.offset, total_usd=excluded.total_usd, "
                "loop_usd=excluded.loop_usd, fail_streak=excluded.fail_streak, "
                "failed_tools=excluded.failed_tools, trips=excluded.trips, updated_at=excluded.updated_at",
                (sid, path, offset, total, loop, streak, json.dumps(sorted(failed_tools)), trips, time.time()))
    finally:
        con.close()
    why = (f"{streak} consecutive failures" if streak >= limit_n
           else f"${loop:.2f} spent since the first unresolved failure (limit ${limit_usd:.2f})")
    msg = (f"Reckon circuit breaker: {why} ({', '.join(sorted(failed_tools))}). Stop editing and retrying. "
           "Call the reckon-mcp tool `audit_agent_trajectory` (window_minutes=30), read its loops and "
           "recovery advice, and state a new hypothesis before the next change.")
    return {"tripped": tripped, "message": msg, "streak": streak, "loop_usd": loop, "total_usd": total}


def hook_output(payload: dict, result: dict) -> dict | None:
    if not result.get("tripped"):
        return None
    event = payload.get("hook_event_name") or "PostToolUse"
    out: dict = {"systemMessage": f"reckon: loop detected, ${result['loop_usd']:.2f} unverified spend"}
    if event == "PostToolUse":
        out.update({"decision": "block", "reason": result["message"]})
    else:
        out["hookSpecificOutput"] = {"hookEventName": event, "additionalContext": result["message"]}
    return out


# ---------------------------------------------------------------- stop


def stop_receipt(payload: dict) -> str:
    path = payload.get("transcript_path")
    if path and os.path.isfile(path):
        r = audit_file(path)
        return r.receipt()
    # no transcript: fall back to what post-tool-use accumulated
    sid = str(payload.get("session_id") or "")
    try:
        con = connect()
        try:
            row = con.execute("SELECT total_usd, loop_usd FROM sessions WHERE session_id = ?", (sid,)).fetchone()
        finally:
            con.close()
    except sqlite3.Error:
        row = None
    total, loop = (row if row else (0.0, 0.0))
    return format_receipt(total, total - loop, loop)


# ---------------------------------------------------------------- cli


def _read_payload() -> dict:
    try:
        raw = sys.stdin.read()
        data = json.loads(raw) if raw.strip() else {}
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    cmd = args[0] if args else ""
    try:
        payload = _read_payload()
        if cmd in ("post-tool-use", "post_tool_use"):
            out = hook_output(payload, record_tool_use(payload))
            if out:
                print(json.dumps(out))
        elif cmd == "stop":
            line = stop_receipt(payload)
            print(json.dumps({"systemMessage": line}) if "--system-message" in args else line)
        else:
            print("usage: reckon-hook {post-tool-use|stop [--system-message]}", file=sys.stderr)
    except Exception as exc:  # noqa: BLE001  fail open: never break the host session
        if os.environ.get("RECKON_DEBUG"):
            print(f"reckon-hook: {exc!r}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
