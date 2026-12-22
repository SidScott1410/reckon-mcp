"""False-positive sweep over your own Claude Code history. Local only: nothing leaves the machine.

    python evals/real_session_sweep.py [transcript_dir] [--sandboxes]    default: ~/.claude/projects

For every session transcript it runs (1) the ledger, listing every loop it flags, and (2) the
PostToolUse breaker, replaying each tool call in order with that call's real dollar cost, so the
spend trigger is exercised too, and listing every call where it would fire. Read each flag: on a
history with no real loops, every flag is a false positive. Exits 1 if anything was flagged.

Folders under /tmp (the evals' own sandboxes and planted traps) are left out unless you pass --sandboxes,
which sweeps only those. Each result is replayed whole, as the live hook sees it.

This measures false positives only. A clean sweep says the rules don't cry wolf on your history,
not how many real loops they catch; the eval and the tests cover that.
"""
from __future__ import annotations

import glob
import os
import sys
import tempfile

os.environ.setdefault("RECKON_PRICES", "builtin")
os.environ["RECKON_STATE_DIR"] = tempfile.mkdtemp(prefix="reckon-sweep-")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from plateau_miner import _full_outputs  # noqa: E402

from reckon_mcp import hooks  # noqa: E402
from reckon_mcp.ledger import audit_file, parse_transcript  # noqa: E402


def worst_case_shadow() -> None:
    """Replays never run anything. A shadow run is scored as the worst case for false positives instead:
    no test moved (the last real count again), so every self-check after a source edit is a flat cycle."""
    from reckon_mcp import plateau, shadow

    last: dict = {}
    wants = plateau.PlateauTracker.wants_shadow

    def spy(self, tool, inp):
        ok = wants(self, tool, inp)
        if ok:
            last["counts"] = (self.last_passed, self.last_total)
        return ok

    plateau.PlateauTracker.wants_shadow = spy
    shadow.run = lambda argv, d, limit=None: (last.get("counts"), "", 0.0)


def replay_breaker(path: str) -> list[tuple[int, str]]:
    t, full = parse_transcript(path), _full_outputs(path)
    sid = "sweep-" + os.path.basename(path)
    costs = iter([c.cost_usd for c in t.calls])
    hooks._new_cost = lambda con, s, p, offset: (next(costs, 0.0), offset)  # real per-call cost
    prompts, pi, fired = sorted(t.prompts, key=lambda p: p.before_call), 0, []
    con = hooks.connect()
    try:
        for c in t.calls:
            while pi < len(prompts) and prompts[pi].before_call <= c.index:
                with con:
                    hooks._set_allowance(con, sid, prompts[pi].allowance)
                pi += 1
            payload = {"session_id": sid, "cwd": t.cwd or "/nonexistent", "tool_name": c.name, "tool_input": c.input,
                       "hook_event_name": "PostToolUseFailure" if c.is_error else "PostToolUse"}
            out = full.get(c.id, c.output)
            if c.is_error:
                payload["error"] = out
            else:
                payload["tool_response"] = ({"stdout": out, "stderr": ""} if c.name == "Bash"
                                            else {"type": "text"})
            res = hooks.record_tool_use(payload)
            if res["tripped"]:
                fired.append((c.index, res["message"]))
    finally:
        con.close()
    return fired


def main() -> int:
    worst_case_shadow()
    args = [a for a in sys.argv[1:] if a != "--sandboxes"]
    root = os.path.expanduser(args[0] if args else "~/.claude/projects")
    files = [f for f in glob.glob(os.path.join(root, "**", "*.jsonl"), recursive=True) if "/subagents/" not in f]
    sandbox = ("-private-tmp-", "-tmp-")
    files = [f for f in files if os.path.relpath(f, root).startswith(sandbox) == ("--sandboxes" in sys.argv)]
    calls = total = waste = 0
    flags: list[str] = []
    for f in sorted(files):
        name = os.path.relpath(f, root)
        try:
            r = audit_file(f)
        except Exception as exc:  # noqa: BLE001
            flags.append(f"{name}: could not parse ({exc!r})")
            continue
        calls += len(r.calls)
        total += r.total_spend_usd
        waste += r.wasted_spend_usd
        for lp in r.loops:
            flags.append(f"{name}: ledger {lp.kind} at calls {lp.call_indices} ({lp.signature})")
        for idx, msg in replay_breaker(f):
            flags.append(f"{name}: breaker would fire at call {idx}: {msg[:100]}")
    print(f"sessions {len(files)} | tool calls {calls} | spend ${total:.2f} | flagged waste ${waste:.2f} "
          f"| flags {len(flags)}")
    for line in flags:
        print("  " + line)
    return 1 if flags else 0


if __name__ == "__main__":
    raise SystemExit(main())
