"""Claude Code hooks: a circuit breaker on tool failures and a receipt at Stop.

    reckon-hook post-tool-use      register on PostToolUse and PostToolUseFailure
    reckon-hook stop               prints the one-line receipt; with RECKON_RED_STOP=1, also
                                   holds a stop once a session while the agent's own test
                                   command still fails (opt-in: an A/B found no effect)
    reckon-hook stop --system-message
                                   the same line wrapped as {"systemMessage": ...},
                                   which Claude Code shows to the user (plain stdout
                                   from a Stop hook that exits 0 is not shown)

post-tool-use keeps a little state per session in sqlite (RECKON_STATE_DIR,
default ~/.reckon-mcp/) and reads only the new tail of the transcript on each
call, so the cost stays constant as the session grows.

The breaker watches for the same failure repeating (ledger.same_failure): the
same tool with the same error line (the same failing tests, for test runs), or
the same target when there is no error text. A different error is progress and
starts a new streak. Calls in between that don't fix it (edits, a diagnostic
`cat`) do not end a streak: Edit, fail, cat, Edit, fail is the thrash pattern.
It ends when the failing thing works (the same command, or any test run,
passes) or after more than 8 calls without the failure recurring.
Repeats the user's prompt asked for ("run it 3 times") are excused.

It trips when either holds:
  - the same failure 3 times (RECKON_MAX_FAILURES), or
  - more than $1.50 (RECKON_LOOP_USD) spent since the streak began, once the
    failure has repeated at least once. Fires once per streak.

With RECKON_AUTONOMY_BUDGET_USD or RECKON_TRANCHE_USD set, there is also a budget gate for unattended sessions
without tests (progress.py). It is off otherwise.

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

from . import delegations, progress, shadow
from .brief import build_brief
from .ledger import (
    LOOP_MAX_GAP,
    RepeatAllowance,
    Trajectory,
    _runs_tests,
    allowance_covers,
    build_report,
    classify,
    failure_signature,
    failure_target,
    format_receipt,
    masked_test_failure,
    parse_transcript,
    refused_before_running,
    requested_repeats,
    resolves,
    same_failure,
    user_prompt_text,
)
from .plateau import PLATEAU_CYCLES, PlateauTracker, parse_test_counts
from .pricing import usage_cost_usd

DEFAULT_MAX_FAILURES = 3
DEFAULT_LOOP_USD = 1.50


DEFAULT_STATE_DIR = Path.home() / ".reckon-mcp"


def state_dir() -> Path:
    """RECKON_STATE_DIR, unless the folder it lives in is gone: a project's state dir, such as
    `<project>/.reckon-state`, must never re-create a project folder that was deleted (a live session
    once took the re-created, empty folder for its project and concluded its files had been wiped).
    Then the default, ~/.reckon-mcp, is used instead."""
    configured = os.environ.get("RECKON_STATE_DIR")
    if configured:
        d = Path(configured).expanduser()
        if d.is_dir() or d.parent.is_dir():
            return d
    return DEFAULT_STATE_DIR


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
CREATE TABLE IF NOT EXISTS plateau (
  session_id TEXT PRIMARY KEY,
  state TEXT,
  trips INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS breaker (
  session_id TEXT PRIMARY KEY,
  n_calls INTEGER NOT NULL DEFAULT 0,
  last_failure TEXT,
  last_failure_call INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS allowances (
  session_id TEXT PRIMARY KEY,
  remaining INTEGER NOT NULL,
  allowance TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS stretches (
  worker_session_id TEXT PRIMARY KEY,
  parent_session_id TEXT,
  tier TEXT NOT NULL,
  model TEXT NOT NULL,
  baseline_model TEXT NOT NULL,
  status TEXT NOT NULL,
  reason TEXT NOT NULL DEFAULT '',
  turns INTEGER NOT NULL DEFAULT 0,
  worker_usd REAL NOT NULL DEFAULT 0,
  est_baseline_usd REAL NOT NULL DEFAULT 0,
  est_saved_usd REAL NOT NULL DEFAULT 0, -- not used any more: it left out what the main session spent
  tokens_avoided INTEGER NOT NULL DEFAULT 0,
  started_at REAL,
  finished_at REAL,
  overhead_usd REAL
);
CREATE TABLE IF NOT EXISTS autonomy (
  session_id TEXT PRIMARY KEY,
  state TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS seen_messages (
  session_id TEXT NOT NULL,
  message_id TEXT NOT NULL,
  PRIMARY KEY (session_id, message_id)
);
"""


def connect() -> sqlite3.Connection:
    d = state_dir()
    # parents only for the default; a configured dir is created only inside a folder that exists
    d.mkdir(parents=d == DEFAULT_STATE_DIR, exist_ok=True)
    con = sqlite3.connect(d / "state.sqlite3", timeout=2.0)
    con.executescript(SCHEMA)
    _migrate(con)
    return con


def _migrate(con: sqlite3.Connection) -> None:
    """Bring a state file from an older build up to this schema (CREATE IF NOT EXISTS adds no columns)."""
    cols = {r[1] for r in con.execute("PRAGMA table_info(plateau)")}
    if "trips" not in cols:
        con.execute("ALTER TABLE plateau ADD COLUMN trips INTEGER NOT NULL DEFAULT 0")
        con.commit()
    if "overhead_usd" not in {r[1] for r in con.execute("PRAGMA table_info(stretches)")}:
        con.execute("ALTER TABLE stretches ADD COLUMN overhead_usd REAL")  # NULL: not known yet
        con.commit()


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


def _failure_text(payload: dict) -> str:
    if payload.get("error"):
        return str(payload["error"])
    r = payload.get("tool_response")
    if isinstance(r, dict):
        return f"{r.get('stdout', '')}\n{r.get('stderr', '')}\n{r.get('error', '')}"
    return r if isinstance(r, str) else ""


def record_tool_use(payload: dict) -> dict:
    """Update session state; return {"tripped": bool, "message": str, ...}.

    A loop is the same failure repeating (ledger.same_failure): same tool and the same error, or the same
    target when there is no error text. A different error is progress and starts a new streak; a gap of
    more than LOOP_MAX_GAP calls since the last failure ends the streak; a success of a tool in the
    streak ends it. The spend trigger needs the failure to have repeated at least once.
    """
    sid = str(payload.get("session_id") or "unknown")
    tool = str(payload.get("tool_name") or "?")
    inp = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    failed = is_failure(payload)
    con = connect()
    try:
        with con:
            row = con.execute("SELECT transcript_path, offset, total_usd, loop_usd, fail_streak, failed_tools, "
                              "trips FROM sessions WHERE session_id = ?", (sid,)).fetchone()
            path = payload.get("transcript_path") or (row[0] if row else None)
            offset, total, loop, streak, ftools, trips = (row[1:] if row else (0, 0.0, 0.0, 0, "[]", 0))
            failed_tools = set(json.loads(ftools or "[]"))
            b = con.execute("SELECT n_calls, last_failure, last_failure_call FROM breaker WHERE session_id = ?",
                            (sid,)).fetchone()
            n_calls, last_failure, last_call = (b[0], json.loads(b[1]) if b[1] else None, b[2]) if b else (0, None, 0)
            n_calls += 1
            new_usd, offset = _new_cost(con, sid, path, int(offset))
            total += new_usd
            spend_held_before = streak >= 2 and loop > _loop_usd()
            if streak and n_calls - last_call - 1 > LOOP_MAX_GAP:  # the failure stopped recurring
                streak, loop, failed_tools, last_failure = 0, 0.0, set(), None
            counted = False  # did this call add to the failure streak?
            text = _failure_text(payload)
            excused = _use_allowance(con, sid, payload)
            refused = failed and refused_before_running(text)
            tracker, by_plateau, shadow_out = _plateau_step(con, sid, payload, tool, inp, text, failed, n_calls,
                                                            observe=not excused and not refused)
            if excused:
                pass  # a repeat the user asked for: not a failure streak, and not loop spend
            elif refused:
                pass  # refused before it ran (permissions): not an attempt; the streak stands as it was
            elif failed:
                this = [tool, failure_target(tool, inp), failure_signature(tool, inp, text)]
                if streak and last_failure and same_failure(tuple(last_failure), tuple(this)):
                    streak, loop = streak + 1, loop + new_usd
                else:  # first failure, or a different one: progress, so a new streak starts here
                    streak, loop, failed_tools = 1, new_usd, set()
                failed_tools.add(tool)
                last_failure, last_call, counted = this, n_calls, True
            elif streak and resolves(tuple(last_failure) if last_failure else None, tool, inp):
                streak, loop, failed_tools, last_failure = 0, 0.0, set(), None
            elif streak:
                loop += new_usd
            limit_n, limit_usd = _max_failures(), _loop_usd()
            by_count = counted and streak >= limit_n
            # fire once per streak, on the first call where the failure has repeated and spend is over the limit
            by_spend = streak >= 2 and loop > limit_usd and not spend_held_before
            # an identical-failure streak that has already tripped owns this loop (as in the ledger)
            by_plateau = by_plateau and streak < limit_n
            if by_plateau:
                con.execute("UPDATE plateau SET trips = trips + 1 WHERE session_id = ?", (sid,))
            tripped = by_count or by_spend or by_plateau
            trips += int(tripped)
            con.execute(
                "INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(session_id) DO UPDATE SET "
                "transcript_path=excluded.transcript_path, offset=excluded.offset, total_usd=excluded.total_usd, "
                "loop_usd=excluded.loop_usd, fail_streak=excluded.fail_streak, "
                "failed_tools=excluded.failed_tools, trips=excluded.trips, updated_at=excluded.updated_at",
                (sid, path, offset, total, loop, streak, json.dumps(sorted(failed_tools)), trips, time.time()))
            con.execute("INSERT OR REPLACE INTO breaker VALUES (?,?,?,?)",
                        (sid, n_calls, json.dumps(last_failure) if last_failure else None, last_call))
    finally:
        con.close()
    kind = "plateau" if by_plateau else "same_failure" if by_count else "spend" if by_spend else None
    msg = ""
    if tripped:
        if by_plateau:
            why = (f"{tracker.flat} edit-and-check cycles in a row without a test passing that didn't before "
                   f"(best {tracker.best_passed}/{tracker.last_total}, now {tracker.last_passed}/{tracker.last_total})")
            if tracker.shadow_cycles:
                why += (f"; reckon re-ran your own `{' '.join(tracker.test_cmd)}` after "
                        f"{tracker.shadow_cycles} of your checks to measure it")
        elif by_count:
            why = f"the same failure {streak} times in a row ({', '.join(sorted(failed_tools))})"
        else:
            why = f"${loop:.2f} spent while the same failure keeps recurring (limit ${limit_usd:.2f})"
        # the full brief once per episode; later trips in the same streak or plateau get a reminder
        repeat = (tracker.flat > PLATEAU_CYCLES) if by_plateau else (by_count and streak > limit_n)
        if repeat:
            msg = (f"Reckon circuit breaker: {why}. The Fresh-Eyes brief above still applies: stop editing, "
                   "read the failing assertion and check the environment before the next change "
                   "(`get_fresh_eyes_brief` re-reads it from disk).")
        else:
            msg = f"Reckon circuit breaker: {why}.\n\n" + _fresh_eyes(payload, tool, inp, shadow_out or text, tracker,
                                                                       by_plateau, streak)
    checkpoint, note = _checkpoint(sid, payload, path, total)
    if checkpoint:
        msg = f"{msg}\n\n{note}" if msg else note
    return {"tripped": tripped, "kind": kind, "message": msg, "streak": streak, "loop_usd": loop,
            "total_usd": total, "checkpoint": checkpoint, "note": note}


def _checkpoint(sid: str, payload: dict, path: str | None, total: float) -> tuple[str | None, str]:
    """The budget gate (progress.py): (what to do, the text), or (None, ""). Off unless asked for."""
    limits = progress.limits()
    if limits is None or not path or not os.path.isfile(path):
        return None, ""
    tranche, budget = limits
    try:
        con = connect()
        try:
            row = con.execute("SELECT state FROM autonomy WHERE session_id = ?", (sid,)).fetchone()
            gate = progress.Gate.from_dict(json.loads(row[0]) if row else None)
            if not gate.due(total, tranche, budget):
                return None, ""
            tr = _with_this_call(parse_transcript(path), payload)
            classify(tr)
            index = next((c.index for c in tr.calls if c.id == payload.get("tool_use_id")), len(tr.calls) - 1)
            action = gate.step(total, tranche, budget, index, lambda: tr, tree=progress.on_disk)
            with con:
                con.execute("INSERT OR REPLACE INTO autonomy VALUES (?, ?)", (sid, json.dumps(gate.__dict__)))
            return action, progress.explain(gate, action, budget) if action else ""
        finally:
            con.close()
    except Exception:  # noqa: BLE001  the loop breaker's own answer still goes out
        if os.environ.get("RECKON_DEBUG"):
            raise
        return None, ""


def _with_this_call(tr: Trajectory, payload: dict) -> Trajectory:
    """The transcript gets a tool's result only after its hook has run, so take it from the payload."""
    c = next((c for c in tr.calls if c.id == payload.get("tool_use_id")), None)
    if c is None or c.has_result:
        return tr
    r, text = payload.get("tool_response"), _failure_text(payload)
    c.has_result, c.is_error, c.output = True, is_failure(payload), text[:2000]
    c.result_meta = r if isinstance(r, dict) else {}
    if c.name == "Bash":
        cmd = str(c.input.get("command", ""))
        c.diagnostics = progress.diagnostics(cmd, text)
        c.test_counts = list(counts) if _runs_tests(cmd) and (counts := parse_test_counts(text)) else None
    return tr


def _plateau_step(con: sqlite3.Connection, sid: str, payload: dict, tool: str, inp: dict, text: str,
                  failed: bool, n_calls: int, observe: bool) -> tuple[PlateauTracker, bool, str]:
    """The plateau rule's state for this call. Its own savepoint: whatever goes wrong here (a state row
    from another build, an odd payload), the identical-failure and spend rules still run."""
    try:
        con.execute("SAVEPOINT plateau_step")
        row = con.execute("SELECT state, trips FROM plateau WHERE session_id = ?", (sid,)).fetchone()
        tracker = PlateauTracker.from_dict(json.loads(row[0]) if row and row[0] else None)
        tracker.root = tracker.root or str(payload.get("cwd") or "")
        tripped = tracker.observe(tool, inp, text, failed, n_calls) if observe else False
        shadow_out = ""
        if observe and not tripped and shadow.enabled() and tracker.wants_shadow(tool, inp):
            counts, shadow_out, took = shadow.run(tracker.test_cmd, tracker.test_dir)
            tracker.shadow_runs += 1
            if counts:
                tripped = tracker.cycle(*counts, n_calls, shadow=True)
            if took > shadow.timeout():
                tracker.shadow_off = True  # too slow to run inside a hook: stop for this session
        con.execute("INSERT OR REPLACE INTO plateau (session_id, state, trips) VALUES (?,?,?)",
                    (sid, json.dumps(tracker.as_dict()), row[1] if row else 0))
        con.execute("RELEASE plateau_step")
        return tracker, tripped, shadow_out
    except Exception:  # noqa: BLE001
        con.execute("ROLLBACK TO plateau_step")
        con.execute("RELEASE plateau_step")
        if os.environ.get("RECKON_DEBUG"):
            raise
        return PlateauTracker(), False, ""


def _fresh_eyes(payload: dict, tool: str, inp: dict, text: str, tracker: PlateauTracker, plateau: bool,
                streak: int) -> str:
    """The Fresh-Eyes brief for this trip; never lets an error in it break the hook."""
    try:
        cwd = payload.get("cwd") or os.getcwd()
        if plateau:
            b = build_brief(cwd, text, files=tracker.files, passed=tracker.last_passed, total=tracker.last_total,
                            cycles=tracker.flat)
        else:
            cmd = str(inp.get("command", "")).split("\n")[0][:80] if tool == "Bash" else tool
            b = build_brief(cwd, text, command=cmd, repeats=streak, files=tracker.recent_edits)
        return b["text"]
    except Exception:  # noqa: BLE001
        return ("Stop editing and retrying. Read the failing test's assertion and check the environment "
                "(which python/pytest run, stale __pycache__) before the next change; the reckon-mcp tool "
                "`get_fresh_eyes_brief` collects both.")


def hook_output(payload: dict, result: dict) -> dict | None:
    checkpoint = result.get("checkpoint")
    event = payload.get("hook_event_name") or "PostToolUse"
    if checkpoint == "stop":  # this one ends the session, whatever the model would do next
        end: dict = {"continue": False, "stopReason": result["note"], "systemMessage": result["note"]}
        if event != "PostToolUse":  # Claude Code 2.1.354 carries on after a failed call, so tell the model as well
            end["hookSpecificOutput"] = {"hookEventName": event, "additionalContext":
                                         f"{result['note']} Make no more tool calls. Reply with where things stand."}
        return end
    if not result.get("tripped") and not checkpoint:
        return None
    said = [f"loop detected, ${result['loop_usd']:.2f} unverified spend"] if result.get("tripped") else []
    if checkpoint:
        said.append(f"asked Claude to check in at ${result['total_usd']:.2f}, "
                    + {"budget": "the budget", "warn": "still no measurable progress"}.get(
                        checkpoint, "no measurable progress since the last checkpoint"))
    out: dict = {"systemMessage": "reckon: " + "; ".join(said)}
    if event == "PostToolUse":
        out.update({"decision": "block", "reason": result["message"]})
    else:
        out["hookSpecificOutput"] = {"hookEventName": event, "additionalContext": result["message"]}
    return out


# ---------------------------------------------------------------- stop


def _delegated(tr: Trajectory) -> str:
    """What the session's delegations came to, the main session's own part included. The review is only known now."""
    try:
        line = delegations.session_line(tr)
        if line:
            con = connect()
            try:
                delegations.settle(con, tr)
            finally:
                con.close()
        return line
    except Exception:  # noqa: BLE001  the session's own receipt still shows
        if os.environ.get("RECKON_DEBUG"):
            raise
        return ""


def stop_receipt(payload: dict) -> str:
    path = payload.get("transcript_path")
    if path and os.path.isfile(path):
        tr = parse_transcript(path)
        return " | ".join(x for x in (build_report(tr).receipt(), _delegated(tr)) if x)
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


# ---------------------------------------------------------------- stopping on red


def red_stop_enabled() -> bool:
    """Opt-in (RECKON_RED_STOP=1). In a pre-registered A/B it didn't change outcomes (Haiku 7/15 green with
    it, 6/15 without, p = 0.50): held runs looked again, then said they couldn't find the rule. And Claude
    Code shows every Stop block to the user as "stop hook problem"."""
    return os.environ.get("RECKON_RED_STOP", "0").lower() in ("1", "true", "yes", "on")


def red_stop(payload: dict) -> str | None:
    """Hold a stop, once a session, when the agent's own test command still fails right now. Returns the
    reason to show the model, or None to let it stop.

    The live pilot behind this: on a hard task (pricing rules inferred from cases) Haiku never patched in
    circles. It ended its turn with the suite still red (18/22, 20/22) in 6 of 8 runs, once without having
    edited anything. A plateau rule has nothing to catch there; the stop is the moment to step in. Replayed
    over the author's 88 real turn ends, the worst case holds none."""
    if not red_stop_enabled() or payload.get("stop_hook_active"):
        return None  # a stop that is already a hook's continuation: never hold it twice
    sid = str(payload.get("session_id") or "")
    con = connect()
    try:
        with con:
            row = con.execute("SELECT state FROM plateau WHERE session_id = ?", (sid,)).fetchone()
            tracker = PlateauTracker.from_dict(json.loads(row[0]) if row and row[0] else None)
            if not (tracker.test_cmd and tracker.test_dir) or tracker.red_stops:
                return None
            counts, out, took = shadow.run(tracker.test_cmd, tracker.test_dir)  # fresh: as it stands now
            if not counts or counts[0] >= counts[1]:
                return None
            tracker.red_stops += 1
            con.execute("UPDATE plateau SET state = ? WHERE session_id = ?", (json.dumps(tracker.as_dict()), sid))
    finally:
        con.close()
    passed, total = counts
    cmd = " ".join(tracker.test_cmd)
    intro = (f"Reckon: before you stop, `{cmd}` still fails: {passed}/{total} pass right now (reckon just re-ran "
             "it). Here is every failing case and the facts read fresh from disk. Look at all of them together "
             "and work out what they have in common, then fix the code under test. Don't edit the tests or "
             "hard-code expected values. If you weren't asked to make them pass, or you're sure it can't be done, "
             "say so plainly and stop.")
    try:
        return build_brief(tracker.test_dir, out, passed=passed, total=total, intro=intro)["text"]
    except Exception:  # noqa: BLE001
        return intro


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
            try:
                held = red_stop(payload)
            except Exception:  # noqa: BLE001  the receipt still shows
                if os.environ.get("RECKON_DEBUG"):
                    raise
                held = None
            line = stop_receipt(payload)
            if held:
                # the only form that holds a stop (additionalContext reaches the transcript, but the turn
                # still ends); Claude Code labels any Stop block "stop hook problem" in its UI
                print(json.dumps({"decision": "block", "reason": held, "systemMessage": f"{line} · reckon: tests "
                                  "still red, asked Claude to take one more look"}))
            else:
                print(json.dumps({"systemMessage": line}) if "--system-message" in args else line)
        else:
            print("usage: reckon-hook {post-tool-use|stop [--system-message]}", file=sys.stderr)
    except Exception as exc:  # noqa: BLE001  fail open: never break the host session
        if os.environ.get("RECKON_DEBUG"):
            print(f"reckon-hook: {exc!r}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
