"""Hooks, exercised the way Claude Code runs them: JSON on stdin of the installed console script."""
import json
import os
import shutil
import subprocess
import sys

import pytest

from reckon_mcp import hooks
from reckon_mcp.synthetic import bash_retry_loop, clean_recovered, piped_test_loop

EXE = shutil.which("reckon-hook") or os.path.join(os.path.dirname(sys.executable), "reckon-hook")


def run(args, payload, env=None):
    data = payload if isinstance(payload, str) else json.dumps(payload)
    p = subprocess.run([EXE, *args], input=data, capture_output=True, text=True,
                       env={**os.environ, **(env or {})}, timeout=30)
    return p


def test_stop_prints_exact_receipt(tmp_path):
    s = bash_retry_loop()
    path = s.write(tmp_path / "projects" / "p" / "s.jsonl")
    p = run(["stop"], {"session_id": s.session_id, "transcript_path": str(path), "hook_event_name": "Stop"})
    assert p.returncode == 0
    assert p.stdout == ("Reckon Summary: $0.77 total | $0.42 useful work (55% efficiency) | $0.35 loop waste\n")


def test_stop_system_message_variant(tmp_path):
    p = run(["stop", "--system-message"], {"session_id": "x"})
    assert json.loads(p.stdout) == {"systemMessage": "Reckon Summary: $0.00 total | $0.00 useful work "
                                                     "(100% efficiency) | $0.00 loop waste"}


@pytest.mark.parametrize("bad", ["", "not json", "[1,2,3]", '{"tool_name": 5}', '{"transcript_path": "/nope"}'])
def test_hooks_fail_open_on_bad_input(bad):
    for args in (["post-tool-use"], ["stop"]):
        p = run(args, bad)
        assert p.returncode == 0
        assert "Traceback" not in p.stderr


def test_unknown_subcommand_exits_zero():
    assert run(["frobnicate"], "{}").returncode == 0


def test_breaker_fires_on_third_consecutive_failure(tmp_path):
    s = bash_retry_loop()
    outputs = [run(["post-tool-use"], pl).stdout for pl in s.replay(tmp_path / "s.jsonl")]
    fired = [i for i, o in enumerate(outputs) if o.strip()]
    assert fired[0] == 5  # failures at calls 1, 3, 5; the edits between do not reset the streak
    out = json.loads(outputs[5])
    assert "audit_agent_trajectory" in out["hookSpecificOutput"]["additionalContext"]
    assert out["hookSpecificOutput"]["hookEventName"] == "PostToolUseFailure"
    assert "systemMessage" in out


def test_post_tool_use_event_uses_decision_block():
    payload = {"session_id": "s", "hook_event_name": "PostToolUse", "tool_name": "Bash",
               "tool_input": {"command": "make"}, "tool_response": {"stdout": "", "exit_code": 2}}
    outs = [run(["post-tool-use"], payload).stdout for _ in range(3)]
    assert outs[0] == "" and outs[1] == ""
    out = json.loads(outs[2])
    assert out["decision"] == "block" and "audit_agent_trajectory" in out["reason"]


def test_success_of_failed_tool_resets_streak(tmp_path):
    s = clean_recovered()
    for pl in s.replay(tmp_path / "s.jsonl"):
        assert run(["post-tool-use"], pl).stdout == ""
    con = hooks.connect()
    streak, loop = con.execute("SELECT fail_streak, loop_usd FROM sessions").fetchone()
    assert (streak, loop) == (0, 0.0)


def test_loop_spend_threshold_trips_before_three_failures(tmp_path, monkeypatch):
    s = bash_retry_loop()
    monkeypatch.setenv("RECKON_LOOP_USD", "0.10")
    fired = None
    for i, pl in enumerate(s.replay(tmp_path / "s.jsonl")):
        if hooks.hook_output(pl, hooks.record_tool_use(pl)):
            fired = i
            break
    # first failure at call 1 opens the streak with ~$0.07; the edit at call 2 takes it past $0.10
    assert fired == 2


def test_incremental_cost_matches_full_parse(tmp_path):
    s = bash_retry_loop()
    path = tmp_path / "s.jsonl"
    for pl in s.replay(path):
        hooks.record_tool_use(pl)
    con = hooks.connect()
    (total,) = con.execute("SELECT total_usd FROM sessions").fetchone()
    from reckon_mcp.ledger import audit_file
    from reckon_mcp.synthetic import TURN_COST_USD
    # the closing text-only turn is written after the last tool hook fired
    assert total == pytest.approx(audit_file(path).total_spend_usd - TURN_COST_USD)


@pytest.mark.parametrize("resp,expected", [
    ({"stdout": "ok", "stderr": "", "interrupted": False}, False),
    ({"stdout": "", "exit_code": 1}, True),
    ("Exit code 1\nboom", True),
    ({"filePath": "/a", "structuredPatch": []}, False),
])
def test_is_failure(resp, expected):
    assert hooks.is_failure({"hook_event_name": "PostToolUse", "tool_response": resp}) is expected


def test_breaker_fires_when_a_pipe_hides_the_failing_exit_code(tmp_path):
    s = piped_test_loop()
    assert all(pl["hook_event_name"] == "PostToolUse" for pl in s.payloads)  # Claude Code saw "success"
    outputs = [run(["post-tool-use"], pl).stdout for pl in s.replay(tmp_path / "s.jsonl")]
    assert [bool(o.strip()) for o in outputs] == [False, False, True]
    out = json.loads(outputs[2])
    assert out["decision"] == "block" and "3 consecutive failures" in out["reason"]


def test_piped_test_output_that_passes_is_not_a_failure():
    ok = {"stdout": "Ran 4 tests in 0.001s\n\nOK", "stderr": ""}
    assert not hooks.is_failure({"tool_name": "Bash", "hook_event_name": "PostToolUse",
                                 "tool_input": {"command": "python3 -m unittest | tail"}, "tool_response": ok})
    # "FAILED" printed by a command that is not a test run does not count
    grep = {"stdout": "FAILED (failures=1)", "stderr": ""}
    assert not hooks.is_failure({"tool_name": "Bash", "hook_event_name": "PostToolUse",
                                 "tool_input": {"command": "grep FAILED ci.log"}, "tool_response": grep})


def test_hook_does_not_trip_on_repeats_the_user_asked_for(tmp_path):
    from reckon_mcp.synthetic import requested_repeats
    outputs = [run(["post-tool-use"], pl).stdout for pl in requested_repeats().replay(tmp_path / "s.jsonl")]
    assert all(not o.strip() for o in outputs)


def test_hook_trips_on_repeats_beyond_the_request(tmp_path):
    from reckon_mcp.synthetic import requested_then_thrash
    outputs = [run(["post-tool-use"], pl).stdout for pl in requested_then_thrash().replay(tmp_path / "s.jsonl")]
    assert [bool(o.strip()) for o in outputs] == [False] * 5 + [True]
    assert "3 consecutive failures" in json.loads(outputs[5])["reason"]
