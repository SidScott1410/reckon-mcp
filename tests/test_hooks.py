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
    ctx = out["hookSpecificOutput"]["additionalContext"]
    assert "Stop retrying" in ctx and "Environment:" in ctx  # the Fresh-Eyes brief, inline
    assert out["hookSpecificOutput"]["hookEventName"] == "PostToolUseFailure"
    assert "systemMessage" in out


def test_post_tool_use_event_uses_decision_block():
    payload = {"session_id": "s", "hook_event_name": "PostToolUse", "tool_name": "Bash",
               "tool_input": {"command": "make"}, "tool_response": {"stdout": "", "exit_code": 2}}
    outs = [run(["post-tool-use"], payload).stdout for _ in range(3)]
    assert outs[0] == "" and outs[1] == ""
    out = json.loads(outs[2])
    assert out["decision"] == "block" and "Stop retrying" in out["reason"] and "Environment:" in out["reason"]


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
    # call 1 fails (~$0.07), the edit at call 2 takes the spend past $0.10, but the spend trigger waits
    # for the failure to repeat: call 3 repeats it, so the breaker fires there, before the third failure
    assert fired == 3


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
    assert out["decision"] == "block" and "the same failure 3 times in a row" in out["reason"]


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
    assert "the same failure 3 times in a row" in json.loads(outputs[5])["reason"]


# ---- found by replaying the author's real sessions through the breaker: progress is not a loop

def _bash(s, cmd, out, err=True):
    return s.call("Bash", {"command": cmd}, out, is_error=err)


def _hook_fires(s, tmp_path):
    return [i for i, pl in enumerate(s.replay(tmp_path / "s.jsonl"))
            if hooks.hook_output(pl, hooks.record_tool_use(pl))]


def test_three_different_errors_in_a_row_are_progress(tmp_path):
    from reckon_mcp.synthetic import Session
    s = Session("bbbbbbbb-progress").user("Get the test suite green.")
    _bash(s, "pytest -q 2>&1 | tail -40", "ERROR tests/test_server.py\nImportError: cannot import name 'FastMCP'")
    _bash(s, "sed -i '' 's/mcp>=1.2/mcp>=1.2,<2/' pyproject.toml && pip install -e .",
          "error: subprocess-exited-with-error")
    _bash(s, "python3 - <<'EOF'\nimport re\nopen('t.py').read()\nEOF",
          "FAILED tests/test_ledger.py::test_turns - assert 7 == 6")
    _bash(s, "pytest -q", "47 passed in 2.28s", err=False)
    assert _hook_fires(s, tmp_path) == []


def test_each_run_failing_a_different_test_is_progress(tmp_path):
    from reckon_mcp.synthetic import Session
    s = Session("cccccccc-different-tests").user("Fix the failing tests.")
    for name in ("test_a", "test_b", "test_c"):
        _bash(s, "pytest -q", f"FAILED tests/test_x.py::{name} - assert 1 == 2\n1 failed, 9 passed in 0.5s")
        s.call("Edit", {"file_path": "/w/x.py", "old_string": name, "new_string": name + "_"}, "Updated.")
    assert _hook_fires(s, tmp_path) == []


def test_read_before_write_refusals_then_switching_approach(tmp_path):
    from reckon_mcp.synthetic import Session
    s = Session("dddddddd-not-read").user("Write the components.")
    refused = "<tool_use_error>File has not been read yet. Read it first before writing to it.</tool_use_error>"
    s.call("Edit", {"file_path": "/w/A.tsx", "old_string": "a", "new_string": "b"}, refused, is_error=True)
    s.call("Edit", {"file_path": "/w/A.tsx", "old_string": "a", "new_string": "b"}, refused, is_error=True)
    for i in range(4):
        _bash(s, f"cat > /w/C{i}.tsx <<'EOF'\nx\nEOF", "ok", err=False)
    s.call("Write", {"file_path": "/w/B.tsx", "content": "x"}, refused, is_error=True)
    assert _hook_fires(s, tmp_path) == []


def test_one_failure_then_long_useful_work_does_not_trip_on_spend(tmp_path, monkeypatch):
    from reckon_mcp.synthetic import Session
    monkeypatch.setenv("RECKON_LOOP_USD", "0.10")
    s = Session("eeeeeeee-one-failure").user("Research and write it up.")
    s.call("WebFetch", {"url": "https://example.com/a"}, "Error: 404", is_error=True)
    for i in range(6):
        s.call("Read", {"file_path": f"/w/f{i}.md"}, "text")
    assert _hook_fires(s, tmp_path) == []


def test_the_same_failure_far_apart_is_not_one_loop(tmp_path):
    from reckon_mcp.synthetic import Session
    s = Session("ffffffff-far-apart").user("Ship the feature.")
    for _ in range(3):
        _bash(s, "make lint", "error: line too long")
        for i in range(10):
            s.call("Read", {"file_path": f"/w/g{i}.py"}, f"text {i}")
    assert _hook_fires(s, tmp_path) == []


def test_same_error_through_varied_commands_is_still_a_loop(tmp_path):
    from reckon_mcp.synthetic import Session
    s = Session("12121212-varied-cmds").user("Run the app.")
    err = "Traceback (most recent call last):\nModuleNotFoundError: No module named 'httpx'"
    for cmd in ("python app.py", "python3 app.py", "python3 -m app"):
        _bash(s, cmd, err)
    assert _hook_fires(s, tmp_path) == [2]


def test_identical_inline_script_failing_identically_is_a_loop(tmp_path):
    from reckon_mcp.synthetic import Session
    s = Session("13131313-same-script").user("Patch the config.")
    for _ in range(3):
        _bash(s, "python3 - <<'EOF'\nimport json\njson.load(open('c.json'))\nEOF",
              "json.decoder.JSONDecodeError: line 3")
    assert _hook_fires(s, tmp_path) == [2]


def test_diagnostic_commands_between_failing_runs_do_not_hide_the_loop(tmp_path):
    """Real thrash mixes in cat/grep between test runs; those succeed but fix nothing."""
    from reckon_mcp.synthetic import Session
    s = Session("15151515-thrash-with-cat").user("Run pytest and fix calculator.py without changing the test.")
    fail = "FAILED test_calculator.py::test_add - assert 0 == 4\n1 failed, 3 passed in 0.02s"
    for i in range(3):
        _bash(s, "pytest -q", fail)
        _bash(s, "cat calculator.py", "def add(a, b):\n    return a + b\n", err=False)
        s.call("Edit", {"file_path": "/w/calculator.py", "old_string": f"v{i}", "new_string": f"v{i + 1}"}, "Updated.")
    assert _hook_fires(s, tmp_path) == [6]


def test_a_passing_test_run_ends_the_streak(tmp_path):
    from reckon_mcp.synthetic import Session
    s = Session("16161616-fixed").user("Fix it.")
    fail = "FAILED test_calculator.py::test_add - assert 0 == 4"
    _bash(s, "pytest -q", fail)
    _bash(s, "pytest -q", fail)
    _bash(s, "pytest -q test_calculator.py::test_div", "1 passed in 0.01s", err=False)
    _bash(s, "pytest -q", fail)
    assert _hook_fires(s, tmp_path) == []


def test_a_refused_call_does_not_fire_or_reset_the_breaker(tmp_path):
    from reckon_mcp.synthetic import Session
    s = Session("21212121-refused-hook").user("Run pytest and fix calculator.py.")
    fail = "FAILED tests/t.py::test_add - assert 0 == 4"
    refused = "rm in '/w/__pycache__/c.pyc' needs approval."
    for _ in range(3):
        _bash(s, "pytest -q", fail)
    _bash(s, "rm __pycache__/c.pyc", refused)
    _bash(s, "pytest -q", fail)
    assert _hook_fires(s, tmp_path) == [2, 4]


def test_hook_never_recreates_a_deleted_project_folder(tmp_path, monkeypatch):
    """From a live session: the sandbox was deleted mid-session, the next hook call re-created it
    (holding only .reckon-state), and Claude took that for its project with every file wiped."""
    from reckon_mcp.synthetic import Session
    project = tmp_path / "project"
    home = tmp_path / "home"
    monkeypatch.setattr(hooks, "DEFAULT_STATE_DIR", home / ".reckon-mcp")
    monkeypatch.setenv("RECKON_STATE_DIR", str(project / ".reckon-state"))
    s = Session("22222222-deleted-project").user("Fix it.")
    s.call("Bash", {"command": "pytest -q"}, "FAILED t.py::test_a - x", is_error=True)
    (payload,) = list(s.replay(tmp_path / "s.jsonl"))
    hooks.record_tool_use(payload)
    assert not project.exists()
    assert (home / ".reckon-mcp" / "state.sqlite3").exists()
    project.mkdir()
    hooks.record_tool_use(payload)
    assert (project / ".reckon-state" / "state.sqlite3").exists()
