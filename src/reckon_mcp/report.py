"""`reckon report`: what your agents spent, and how much of it went into loops, as totals only.

    reckon report [--days N] [--json] [--include-temp] [--transcripts DIR]

It reads Claude Code's own transcripts on this machine, runs each through the ledger, and adds up the
results. It sends nothing and writes no files: you read the output, and share it only if you choose.

What it can print is a fixed list (see `Totals.as_dict`): counts, dollars, loop kinds and public Claude
model names. Prompts, code, commands, paths, project names, session ids and dates never enter the totals,
and a model name that isn't in reckon's own price list is shown as "other", since a private deployment's
name can carry an account id.

Two things a plain sum over the files would get wrong:

  - a resumed or forked session's file starts with a copy of the earlier one: each reply counts once, by id,
    and from the file that kept its usage (Claude Code zeroes it on some copies)
  - subagents write their own transcripts: their spend and loops belong to the session that started them

Sessions run in temp folders (test sandboxes, throwaway clones) are left out, and the report says how many.
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from . import __version__
from .hooks import state_dir
from .ledger import Trajectory, classify, default_transcript_dir, parse_transcript
from .pricing import BUILTIN, normalize

SCHEMA = 1
SHARE_WITH = "sidney@reckonresearch.com"  # shown as an option; nothing here opens or sends mail
KINDS = {"bash_retry": "same failing command, run again", "patching_plateau": "edits that passed no new test",
         "repeated_read": "unchanged file, read again", "edit_rollback": "edit made, then undone"}


@dataclass
class Totals:
    sessions: set = field(default_factory=set)
    loop_sessions: set = field(default_factory=set)
    watched_sessions: int = 0  # reckon's own hooks were running, which shortens loops
    days: set = field(default_factory=set)
    replies: int = 0
    unpriced_replies: int = 0
    tool_calls: int = 0
    spend: float = 0.0
    loop_spend: float = 0.0
    late_loop_spend: float = 0.0  # of loop_spend, the part after the loop was already clear
    longest_loop: int = 0
    loops: Counter = field(default_factory=Counter)
    loop_spend_by_kind: Counter = field(default_factory=Counter)
    spend_by_model: Counter = field(default_factory=Counter)
    temp_sessions: set = field(default_factory=set)
    unreadable: int = 0

    def as_dict(self) -> dict:
        """Everything that may leave this module. Only numbers, reckon's version and names from fixed lists."""
        return {
            "schema": SCHEMA, "reckon_version": __version__,
            "sessions": len(self.sessions), "active_days": len(self.days),
            "sessions_with_a_loop": len(self.loop_sessions), "sessions_with_reckon_hooks": self.watched_sessions,
            "model_replies": self.replies, "unpriced_replies": self.unpriced_replies, "tool_calls": self.tool_calls,
            "spend_usd": round(self.spend, 2), "loop_spend_usd": round(self.loop_spend, 2),
            "loop_spend_share": round(self.loop_spend / self.spend, 4) if self.spend else 0.0,
            "loop_spend_after_clear_usd": round(self.late_loop_spend, 2),
            "loops": sum(self.loops.values()), "longest_loop_calls": self.longest_loop,
            "loops_by_kind": {k: {"count": self.loops[k], "usd": round(self.loop_spend_by_kind[k], 2)} for k in KINDS},
            "spend_by_model_usd": {m: round(v, 2) for m, v in sorted(self.spend_by_model.items())},
            "temp_folder_sessions_left_out": len(self.temp_sessions), "unreadable_files": self.unreadable,
        }


def public_model(model: str | None) -> str:
    name = normalize(model or "")
    return name if name in BUILTIN else "other"


def _in_temp(cwd: str | None) -> bool:
    if not cwd:
        return False
    roots = {os.path.realpath(p) for p in ("/tmp", "/var/tmp", "/var/folders", tempfile.gettempdir())}
    real = os.path.realpath(cwd)
    return any(real == r or real.startswith(r + os.sep) for r in roots)


def _watched_ids() -> set[str]:
    """Sessions reckon's hooks saw, from their state file, opened read-only and never created."""
    db = state_dir() / "state.sqlite3"
    if not db.is_file():
        return set()
    try:
        con = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)
        try:
            return {row[0] for row in con.execute("SELECT session_id FROM sessions")}
        finally:
            con.close()
    except sqlite3.Error:
        return set()


def _has_tokens(usage: dict) -> bool:
    return any(usage.get(k) for k in ("input_tokens", "output_tokens", "cache_read_input_tokens",
                                      "cache_creation_input_tokens"))


def add(totals: Totals, traj: Trajectory, seen: set[str], since: float | None) -> None:
    """Add one transcript, counting only replies not seen in an earlier file and not older than `since`."""
    session = traj.session_id or traj.path or ""
    loops = classify(traj)  # over the whole session: a loop is judged with everything around it
    new: set[str] = set()
    for t in traj.turns:
        if t.id in seen or t.model == "<synthetic>":  # Claude Code's own notices, not a model reply
            continue
        if not _has_tokens(t.usage):  # a copy can carry zeroed usage: wait for the original, in whichever file
            continue
        if since is not None and (t.timestamp is None or t.timestamp.timestamp() < since):
            continue
        new.add(t.id)
        totals.replies += 1
        totals.unpriced_replies += t.cost_usd is None
        totals.spend += t.cost_usd or 0.0
        totals.spend_by_model[public_model(t.model)] += t.cost_usd or 0.0
        if t.timestamp:
            totals.days.add(t.timestamp.astimezone().date())
    seen |= new
    if not new:
        return
    totals.sessions.add(session)
    calls = traj.calls
    totals.tool_calls += sum(c.turn_id in new for c in calls)
    for lp in loops:
        counted = [calls[i] for i in lp.call_indices if calls[i].turn_id in new]
        usd = sum(c.cost_usd for c in counted)
        totals.loop_spend += usd
        totals.loop_spend_by_kind[lp.kind] += usd
        totals.late_loop_spend += sum(c.cost_usd for c in counted if c.index > lp.trip_index)
        if calls[lp.trip_index].turn_id in new:  # the loop itself counts where it became one
            totals.loops[lp.kind] += 1
            totals.loop_sessions.add(session)
            totals.longest_loop = max(totals.longest_loop, len(lp.call_indices))


def collect(root: Path, days: int | None = None, include_temp: bool = False) -> Totals:
    totals, seen = Totals(), set()
    since = time.time() - days * 86400 if days else None
    files = []
    for p in root.rglob("*.jsonl"):
        try:
            modified = p.stat().st_mtime
        except OSError:
            continue
        if since is None or modified >= since:
            files.append((modified, str(p)))
    for _, path in sorted(files):  # oldest first, so a copied reply is counted in the session it came from
        try:
            traj = parse_transcript(path)
            if not include_temp and _in_temp(traj.cwd):
                if traj.turns:
                    totals.temp_sessions.add(traj.session_id or path)
                continue
            add(totals, traj, seen, since)
        except Exception:  # noqa: BLE001  - one odd transcript must not stop the rest; it is counted instead
            totals.unreadable += 1
    totals.watched_sessions = len(totals.sessions & _watched_ids())
    return totals


def _plural(n: int, word: str) -> str:
    return f"{n:,} {word}{'' if n == 1 else 's'}"


def render(d: dict) -> str:
    lines = [f"reckon report: {_plural(d['sessions'], 'session')} on {_plural(d['active_days'], 'day')}, "
             f"{_plural(d['tool_calls'], 'tool call')}", ""]
    if d["sessions"]:
        lines += [f"  Spend            ${d['spend_usd']:,.2f}  at API list prices, which subscriptions don't pay",
                  f"  Spent in loops   ${d['loop_spend_usd']:,.2f}  {d['loop_spend_share']:.1%} of spend",
                  f"  Loops            {d['loops']:,}  in {d['sessions_with_a_loop']:,} of "
                  f"{_plural(d['sessions'], 'session')}"]
    if d["loops"]:
        lines += [f"  Longest loop     {_plural(d['longest_loop_calls'], 'call')}",
                  f"  Avoidable        ${d['loop_spend_after_clear_usd']:,.2f}  spent after the loop was already clear",
                  "", "  Loops by kind"]
        lines += [f"    {KINDS[k]:<34}{v['count']:>5,}   ${v['usd']:,.2f}" for k, v in d["loops_by_kind"].items()
                  if v["count"]]
    if d["sessions"]:
        lines += ["", "  Spend by model"]
        lines += [f"    {m:<34}{'':>5}   ${usd:,.2f}" for m, usd in
                  sorted(d["spend_by_model_usd"].items(), key=lambda kv: -kv[1])]
    notes = []
    if d["temp_folder_sessions_left_out"]:
        notes.append(f"Left out {_plural(d['temp_folder_sessions_left_out'], 'session')} run in temp folders "
                     "(--include-temp counts them).")
    if d["unpriced_replies"]:
        notes.append(f"{d['unpriced_replies']:,} of {d['model_replies']:,} model replies had no known price "
                     "and count as $0.")
    if d["sessions_with_reckon_hooks"]:
        notes.append(f"reckon's hooks were running in {_plural(d['sessions_with_reckon_hooks'], 'session')}, "
                     "which shortens loops.")
    if d["unreadable_files"]:
        notes.append(f"{_plural(d['unreadable_files'], 'transcript')} couldn't be read.")
    notes.append("Loops are found by fixed rules: they miss some, and can mistake a deliberate repeat for one.")
    lines += ["", *(f"  {n}" for n in notes), "",
              "Nothing was sent or saved, and reckon never sends this for you."]
    if d["sessions"]:
        lines += ["",
                  "Optional: share these totals to help measure how often real sessions loop. Run the same command",
                  f"with --json, read all of what it prints first, then email it yourself to {SHARE_WITH}.",
                  "It holds no prompts, code, commands, paths, project names or dates."]
    return "\n".join(lines)


def report(days: int | None = None, as_json: bool = False, include_temp: bool = False,
           transcripts: str | None = None, out=None) -> int:
    out = out or sys.stdout
    root = Path(transcripts).expanduser() if transcripts else default_transcript_dir()
    if not root.is_dir():
        print("reckon report: no Claude Code transcripts found (looked in ~/.claude/projects, or the folder "
              "you gave).", file=sys.stderr)
        return 1
    d = collect(root, days, include_temp).as_dict()
    print(json.dumps(d, indent=2) if as_json else render(d), file=out)
    return 0
