"""A stand-in for `claude -p`: plays the steps in $FAKE_CLAUDE_PLAN and prints Claude Code's stream-json events.

A usage of 1,000 new and 20,000 cached prompt tokens a turn, unless {"prompt": n} changes the cached part.
Steps: {"write": [path, text]}, {"edit": [path, old, new]}, {"bash": [command, output, is_error]}, {"say": text},
{"sleep": seconds}, {"touch": [path, text]} (a change that never shows in the stream), {"end": subtype, ...}.
"""
import json
import os
import sys
import time
from pathlib import Path

args = sys.argv[1:]
sid, model = args[args.index("--session-id") + 1], args[args.index("--model") + 1]
Path(os.environ["FAKE_CLAUDE_LOG"]).write_text(json.dumps({"args": args, "worker": os.environ.get(
    "RECKON_STRETCH_WORKER"), "cwd": os.getcwd()}))
usage = {"input_tokens": 1000, "output_tokens": 500, "cache_read_input_tokens": 20000, "cache_creation_input_tokens": 0}
n = 0


def emit(ev):
    print(json.dumps({**ev, "session_id": sid}), flush=True)


def turn(block):
    global n
    n += 1
    emit({"type": "assistant", "message": {"id": f"m{n}", "model": model, "usage": usage, "content": [block]}})


def tool(name, inp, output, error=False, extra=None):
    turn({"type": "tool_use", "id": f"t{n + 1}", "name": name, "input": inp})
    emit({"type": "user", "tool_use_result": extra or {}, "message": {"content": [
        {"type": "tool_result", "tool_use_id": f"t{n}", "content": output, "is_error": error}]}})


end = {"type": "result", "subtype": "success", "is_error": False, "result": "Done."}
for step in json.loads(os.environ["FAKE_CLAUDE_PLAN"]):
    (kind, v), = step.items()
    if kind == "write":
        p = Path(v[0]).resolve()
        old = p.read_text() if p.exists() else None
        p.write_text(v[1])
        tool("Write", {"file_path": str(p), "content": v[1]}, "ok", extra={"originalFile": old})
    elif kind == "edit":
        p = Path(v[0]).resolve()
        p.write_text(p.read_text().replace(v[1], v[2]))
        tool("Edit", {"file_path": str(p), "old_string": v[1], "new_string": v[2]}, "ok")
    elif kind == "bash":
        tool("Bash", {"command": v[0]}, v[1], v[2])
    elif kind == "touch":
        Path(v[0]).write_text(v[1])
    elif kind == "prompt":
        usage = {**usage, "cache_read_input_tokens": v}
    elif kind == "sleep":
        time.sleep(v)
    elif kind == "say":
        turn({"type": "text", "text": v})
        end["result"] = v
    elif kind == "end":
        end.update(v)
emit({**end, "num_turns": n, "total_cost_usd": 0.002 * n})
