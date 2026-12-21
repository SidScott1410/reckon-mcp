"""Shadow test runs: the hook measures progress itself when the agent checks its work another way."""
import subprocess
import sys

import pytest

from reckon_mcp import hooks, shadow
from reckon_mcp.plateau import PlateauTracker

PY = sys.executable  # an interpreter with pytest installed

TESTS = """\
import pytest
from shop.orders import price


@pytest.mark.parametrize("x,want", [(1, 10), (2, 20), (3, 31), (4, 41)])
def test_price(x, want):
    assert price(x) == want
"""


def project(tmp_path):
    (tmp_path / "shop").mkdir(parents=True)
    (tmp_path / "shop" / "__init__.py").write_text("")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_orders.py").write_text(TESTS)
    (tmp_path / "pyproject.toml").write_text('[tool.pytest.ini_options]\npythonpath = ["."]\n')
    set_price(tmp_path, "x * 10")  # 2/4 pass
    return tmp_path


def set_price(root, expr):
    (root / "shop" / "orders.py").write_text(f"def price(x):\n    return {expr}\n")


def test_command_extracts_the_test_run():
    assert shadow.test_command("cd /p && FOO=1 python3 -m pytest -q 2>&1 | tail -30", "/r") == \
        (["python3", "-m", "pytest", "-q"], "/p")
    assert shadow.test_command("python3 -m pytest -q tests/", "/r") == \
        (["python3", "-m", "pytest", "-q", "tests/"], "/r")
    assert shadow.test_command("cd sub; pytest", "/r") == (["pytest"], "/r/sub")
    assert shadow.test_command("pytest $(cat args)", "/r") is None  # needs a shell: not re-run
    assert shadow.test_command("ls -la", "/r") is None


def test_run_counts_and_leaves_no_bytecode_or_cache(tmp_path):
    root = project(tmp_path)
    counts, out, took = shadow.run([PY, "-m", "pytest", "-q"], str(root))
    assert counts == (2, 4) and "2 failed" in out and took < 30
    assert not list(root.rglob("__pycache__")) and not (root / ".pytest_cache").exists()


def test_run_never_raises():
    assert shadow.run(["no-such-binary-xyz"], "/")[0] is None
    assert shadow.run([PY, "-c", "import time; time.sleep(5)"], "/", limit=0.2)[2] == float("inf")


def test_wants_shadow_only_for_a_self_check_after_a_source_edit():
    t = PlateauTracker(test_cmd=["pytest"], test_dir="/r")
    probe = {"command": "python3 probe.py"}
    assert not t.wants_shadow("Bash", probe)  # no edit yet
    t.observe("Edit", {"file_path": "/r/shop/orders.py"}, "ok", False)
    assert t.wants_shadow("Bash", probe)
    assert t.wants_shadow("Bash", {"command": "cd /r && python3 -c 'from shop.orders import price; print(price(3))'"})
    assert t.wants_shadow("Bash", {"command": "python3 - <<'EOF'\nprint(1)\nEOF"})
    assert not t.wants_shadow("Bash", {"command": "python3 -m pytest -q"})  # a real test run: counted directly
    assert t.wants_shadow("Bash", {"command": "cd /src/pytest-plugin && python3 probe.py"})  # "pytest" in a path
    assert not t.wants_shadow("Bash", {"command": "python3 -m pip install x"})
    assert not t.wants_shadow("Bash", {"command": "git diff"})
    assert not t.wants_shadow("Read", {"file_path": "/r/x.py"})
    assert not PlateauTracker().wants_shadow("Bash", probe)  # no test command seen yet


def payload(sid, root, tool, inp, out="", failed=False):
    p = {"session_id": sid, "cwd": str(root), "tool_name": tool, "tool_input": inp}
    if failed:
        return {**p, "hook_event_name": "PostToolUseFailure", "error": out}
    resp = {"stdout": out, "stderr": ""} if tool == "Bash" else {"type": "text"}
    return {**p, "hook_event_name": "PostToolUse", "tool_response": resp}


def agent_test_run(sid, root):
    cmd = f"cd {root} && {PY} -m pytest -q 2>&1 | tail -20"
    out = subprocess.run([PY, "-m", "pytest", "-q", "-p", "no:cacheprovider"], cwd=root, capture_output=True,
                         text=True).stdout
    return hooks.record_tool_use(payload(sid, root, "Bash", {"command": cmd}, out))


def edit_and_probe(sid, root, expr):
    set_price(root, expr)
    hooks.record_tool_use(payload(sid, root, "Edit", {"file_path": str(root / "shop" / "orders.py")}, "ok"))
    return hooks.record_tool_use(payload(sid, root, "Bash", {"command": f"cd {root} && python3 probe.py"},
                                         "price(3) = 30"))


def test_hook_catches_a_plateau_run_through_probe_scripts(tmp_path):
    root = project(tmp_path / "p")
    sid = "shadow-plateau"
    agent_test_run(sid, root)  # 2/4: the hook learns the test command
    results = [edit_and_probe(sid, root, e) for e in ("x * 10 + (x > 9)", "10 * x", "x * 10 + 0")]  # all 2/4
    assert [r["tripped"] for r in results] == [False, False, True]
    msg = results[-1]["message"]
    assert "3 edit-and-check cycles in a row without a test passing that didn't before (best 2/4, now 2/4)" in msg
    assert "reckon re-ran your own" in msg and "pytest -q` after 3 of your checks" in msg
    assert "Failing cases (got vs expected):" in msg and "test_price[3-31]" in msg


def test_scratch_scripts_outside_the_project_are_not_patching(tmp_path):
    """Live pilot, Haiku: it wrote fit.py, fit2.py, fit3.py in a scratch folder and ran each. That is working
    the rule out, not patching shop/: the source never changed, so the count could not move."""
    root = project(tmp_path / "p")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    sid = "shadow-scratch"
    agent_test_run(sid, root)
    for i in range(4):
        hooks.record_tool_use(payload(sid, root, "Write", {"file_path": str(scratch / f"fit{i}.py")}, "ok"))
        r = hooks.record_tool_use(payload(sid, root, "Bash", {"command": f"python3 {scratch}/fit{i}.py"}, "fit"))
        assert not r["tripped"]


def test_outside():
    from reckon_mcp.plateau import outside
    assert outside("/x/scratch/fit.py", "/r") and not outside("/r/shop/a.py", "/r")
    assert not outside("shop/a.py", "/r") and not outside("/x/a.py", "")


def test_progress_through_probes_does_not_trip(tmp_path):
    root = project(tmp_path / "p")
    sid = "shadow-progress"
    agent_test_run(sid, root)
    results = [edit_and_probe(sid, root, e) for e in ("x * 10 + (x == 3)", "x * 10 + (x > 2)", "x * 10 + (x > 2)")]
    assert not any(r["tripped"] for r in results)  # 3/4 then 4/4


def test_shadow_runs_can_be_turned_off(tmp_path, monkeypatch):
    monkeypatch.setenv("RECKON_SHADOW_TESTS", "0")
    root = project(tmp_path / "p")
    agent_test_run("off", root)
    assert not any(edit_and_probe("off", root, e)["tripped"] for e in ("x*10+(x>2)", "x*10+(x==3)", "x*10"))


@pytest.mark.parametrize("limit", ["0.001"])
def test_a_slow_suite_switches_shadow_runs_off(tmp_path, monkeypatch, limit):
    monkeypatch.setenv("RECKON_SHADOW_TIMEOUT", limit)
    root = project(tmp_path / "p")
    agent_test_run("slow", root)
    edit_and_probe("slow", root, "x * 10 + (x > 2)")
    con = hooks.connect()
    import json
    state = json.loads(con.execute("SELECT state FROM plateau WHERE session_id = 'slow'").fetchone()[0])
    con.close()
    assert state["shadow_off"] is True


# ---------------------------------------------------------------- stopping on red


def stop(sid, root, active=False):
    return hooks.red_stop({"session_id": sid, "cwd": str(root), "hook_event_name": "Stop",
                           "stop_hook_active": active})


def edited_red_session(sid, root):
    agent_test_run(sid, root)
    set_price(root, "x * 10 + 0")
    hooks.record_tool_use(payload(sid, root, "Edit", {"file_path": str(root / "shop" / "orders.py")}, "ok"))


@pytest.fixture
def red_stop_on(monkeypatch):
    monkeypatch.setenv("RECKON_RED_STOP", "1")


def test_red_stop_is_off_by_default(tmp_path):
    root = project(tmp_path / "p")
    edited_red_session("default", root)
    assert stop("default", root) is None


def test_red_stop_holds_once_with_every_failing_case(tmp_path, red_stop_on):
    root = project(tmp_path / "p")
    edited_red_session("red", root)
    reason = stop("red", root)
    assert reason.startswith("Reckon: before you stop, `")
    assert "still fails: 2/4 pass right now" in reason and "Don't edit the tests or hard-code" in reason
    assert "test_price[3-31]" in reason and "test_price[4-41]" in reason
    assert stop("red", root) is None  # once a session


def test_red_stop_lets_these_stop(tmp_path, monkeypatch, red_stop_on):
    root = project(tmp_path / "p")
    edited_red_session("active", root)
    assert stop("active", root, active=True) is None  # already a hook's continuation
    edited_red_session("fixed", root)
    set_price(root, "x * 10 + (x > 2)")  # fixed after the last test run: the fresh run is green
    assert stop("fixed", root) is None
    set_price(root, "x * 10")
    agent_test_run("no-edit", root)  # red without an edit (it gave up, or was only asked to look): held once
    assert "If you weren't asked to make them pass" in stop("no-edit", root)
    assert stop("unknown", root) is None
    monkeypatch.setenv("RECKON_RED_STOP", "0")
    edited_red_session("off", root)
    assert stop("off", root) is None


def test_stop_cli_blocks_with_the_receipt(tmp_path, monkeypatch, capsys, red_stop_on):
    import io
    import json
    root = project(tmp_path / "p")
    edited_red_session("cli", root)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"session_id": "cli", "hook_event_name": "Stop"})))
    hooks.main(["stop", "--system-message"])
    out = json.loads(capsys.readouterr().out)
    assert out["decision"] == "block" and "2/4 pass right now" in out["reason"]
    assert "tests still red" in out["systemMessage"]
