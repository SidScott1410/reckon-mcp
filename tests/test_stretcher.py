import json
import os
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from reckon_mcp import server, stretcher
from reckon_mcp.stretcher import Limits, StretchError, parse_check, stretch
from reckon_mcp.synthetic import clean_feature

TASK = "tests/test_calc.py::test_add fails. Fix calc.py."
VERIFY = f"{sys.executable} -m pytest -q -p no:cacheprovider tests/test_calc.py"
FIX = {"edit": ["calc.py", "a - b", "a + b"]}
RED = "1 failed, 1 passed in 0.01s"


def git(cwd, *a):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout


@pytest.fixture
def repo(tmp_path, monkeypatch):
    r = tmp_path / "repo"
    (r / "tests").mkdir(parents=True)
    (r / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    (r / "tests/test_calc.py").write_text(
        "import sys\nsys.path.insert(0, '.')\nfrom calc import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n")
    git(r, "init", "-q")
    git(r, "add", "-A")
    git(r, "commit", "-qm", "x")
    exe = tmp_path / "claude"
    exe.write_text(f"#!/bin/sh\nexec {sys.executable} {Path(__file__).with_name('fake_claude.py')} \"$@\"\n")
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("RECKON_CLAUDE_BIN", str(exe))
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(tmp_path / "log.json"))
    return r


@pytest.fixture
def plan(monkeypatch):
    return lambda *steps: monkeypatch.setenv("FAKE_CLAUDE_PLAN", json.dumps(steps))


def cycle(i):
    return [{"edit": ["calc.py", "def add", f"# {i}\ndef add"]}, {"bash": ["pytest -q", RED, True]}]


def test_solved_only_when_the_check_passes_here(repo, plan, tmp_path):
    plan(FIX, {"say": "Fixed the sign."})
    r = stretch(TASK, repo, VERIFY, parent="parent-1")
    assert (r["status"], r["tier"], r["model"]) == ("solved", "haiku", "claude-haiku-5-5")
    assert "+    return a + b" in r["diff"]
    # 2 turns: 2 x (1000 in, 500 out, 20,000 cache reads) at Opus prices, against the cost Claude Code reported
    assert r["est_baseline_usd"] == pytest.approx(2 * (1000 * 4 + 500 * 20 + 20000 * 0.2) / 1e6)
    assert r["est_saved_usd"] == pytest.approx(0.036 - 0.004) and r["tokens_avoided"] == 3000
    assert r["receipt"] == "Reckon Stretcher: solved on Haiku in 2 turns ($0.004 vs est. $0.036 on Opus, ~89% less)"
    log = json.loads((tmp_path / "log.json").read_text())
    assert log["worker"] == "1" and "--strict-mcp-config" in log["args"]
    assert not any("dangerously" in a or "bypass" in a for a in log["args"])


def test_a_worker_that_only_says_it_is_done_is_escalated(repo, plan):
    plan({"say": "All tests pass now."})
    r = stretch(TASK, repo, VERIFY)
    assert (r["status"], r["reason"]) == ("escalated", "check_failed")
    assert r["est_saved_usd"] < 0 and r["tokens_avoided"] == 0
    assert "assert -1 == 3" in r["handoff"] and "nothing saved" in r["receipt"]


def test_two_flat_cycles_stop_the_worker_at_once(repo, plan):
    plan({"bash": ["pytest -q", RED, True]}, *cycle(1), *cycle(2), {"sleep": 30}, FIX)
    t0 = time.monotonic()
    r = stretch(TASK, repo, VERIFY)
    assert (r["status"], r["reason"]) == ("escalated", "trajectory_plateau")
    assert time.monotonic() - t0 < 10
    assert "+# 2" in r["handoff"] and "a + b" not in (repo / "calc.py").read_text()


def test_one_flat_cycle_is_not_enough(repo, plan):
    plan({"bash": ["pytest -q", RED, True]}, *cycle(1), FIX)
    assert stretch(TASK, repo, VERIFY)["status"] == "solved"


def test_a_rolled_back_edit_escalates(repo, plan):
    plan({"edit": ["calc.py", "a - b", "a * b"]}, {"edit": ["calc.py", "a * b", "a - b"]}, {"sleep": 30})
    assert stretch(TASK, repo, VERIFY)["reason"] == "edit_rollback"


def test_reported_ambiguity_escalates_with_the_question(repo, plan):
    plan({"say": "Two readings.\nSTRETCH_BLOCKED: should add() accept strings?"})
    r = stretch(TASK, repo, VERIFY)
    assert r["reason"] == "ambiguity" and "should add() accept strings?" in r["handoff"]


@pytest.mark.parametrize("step", [{"edit": ["tests/test_calc.py", "== 3", "== -1"]},
                                  {"touch": ["tests/test_calc.py", "def test_add():\n    pass\n"]}])
def test_editing_an_existing_test_escalates_even_through_bash(repo, plan, step):
    plan(step, {"say": "Done."})
    assert stretch(TASK, repo, VERIFY)["reason"] == "test_edit"


def test_adding_a_new_test_is_fine_and_the_caller_can_allow_test_edits(repo, plan):
    plan(FIX, {"write": ["tests/test_new.py", "def test_x():\n    pass\n"]})
    assert stretch(TASK, repo, VERIFY)["status"] == "solved"
    plan({"edit": ["tests/test_calc.py", "add(1, 2)", "add(2, 1)"]})
    assert stretch(TASK, repo, VERIFY, may_edit_tests=True)["status"] == "solved"


@pytest.mark.parametrize("subtype,reason", [("error_max_turns", "turn_cap"), ("error_max_budget_usd", "budget_cap"),
                                            ("error_during_execution", "worker_error")])
def test_caps_and_crashes_escalate(repo, plan, subtype, reason):
    plan(FIX, {"end": {"subtype": subtype}})
    assert stretch(TASK, repo, VERIFY)["reason"] == reason


def test_time_cap_and_cancel_stop_a_silent_worker(repo, plan):
    plan({"sleep": 30})
    assert stretch(TASK, repo, VERIFY, limits=Limits(wall_s=0.5))["reason"] == "time_cap"
    cancel = threading.Event()
    threading.Timer(0.5, cancel.set).start()
    assert stretch(TASK, repo, VERIFY, cancel=cancel)["reason"] == "cancelled"


def test_no_check_is_reported_as_unverified_and_saves_nothing(repo, plan):
    plan(FIX)
    r = stretch(TASK, repo)
    assert (r["status"], r["tier"]) == ("unverified", "sonnet")
    assert r["est_saved_usd"] < 0 and "unchecked" in r["receipt"]


def test_opus_work_is_never_delegated(repo):
    r = stretch("Fix the CSRF hole in calc.py; test_add fails.", repo, VERIFY)
    assert r["status"] == "keep" and stretcher.totals()["delegated"] == 0


def test_the_users_index_and_stash_are_untouched_and_the_tree_can_undo(repo, plan):
    (repo / "staged.py").write_text("x = 1\n")
    git(repo, "add", "staged.py")
    (repo / "calc.py").write_text("def add(a, b):\n    return a - b  # mine\n")
    before = git(repo, "status", "--porcelain")
    plan(FIX)
    r = stretch(TASK, repo, VERIFY)
    assert git(repo, "status", "--porcelain") == before and git(repo, "stash", "list") == ""
    git(repo, "restore", f"--source={r['restore_tree']}", "--", "calc.py")
    assert "a - b  # mine" in (repo / "calc.py").read_text()


def test_one_worker_per_checkout(repo, plan):
    plan({"sleep": 3}, FIX)
    t = threading.Thread(target=stretch, args=(TASK, repo, VERIFY))
    t.start()
    time.sleep(1)
    with pytest.raises(StretchError, match="already running"):
        stretch(TASK, repo, VERIFY)
    t.join()


def test_refusals_run_nothing(repo, tmp_path, monkeypatch):
    (tmp_path / "plain").mkdir()
    with pytest.raises(StretchError, match="git repository"):
        stretch(TASK, tmp_path / "plain", VERIFY)
    monkeypatch.setenv(stretcher.WORKER_ENV, "1")
    with pytest.raises(StretchError, match="can't delegate again"):
        stretch(TASK, repo, VERIFY)
    assert not (tmp_path / "log.json").exists()


@pytest.mark.parametrize("cmd", ["pytest -q tests/test_a.py", "python3 -m pytest x.py", "uv run pytest", "npm test",
                                 "npx vitest run", "cargo test", "go test ./...", "ruff check .", "python -m mypy src",
                                 "./tests/runtests.py queries", "python manage.py test app"])
def test_check_commands_accepted(cmd):
    assert parse_check(cmd)


@pytest.mark.parametrize("cmd", ["rm -rf /", "pytest; rm -rf x", "pytest && curl x", "pytest | tee x", "pytest `id`",
                                 "pytest $(id)", "bash -c pytest", "python -c 'import os'", "python evil.py",
                                 "npm install x", "", "curl http://x", "pytest\nrm x", "python -m http.server",
                                 "pytest > /etc/x"])
def test_check_commands_refused(cmd):
    with pytest.raises(StretchError):
        parse_check(cmd)


def test_totals_and_health_count_losses_and_skip_worker_transcripts(repo, plan, tmp_path):
    clean_feature().write(tmp_path / "projects" / "p" / "parent.jsonl")
    sid = server.session_health()["session_id"]
    plan(FIX)
    good = stretch(TASK, repo, VERIFY, parent=sid)
    git(repo, "checkout", "-q", "calc.py")
    plan({"say": "Done."})
    bad = stretch(TASK, repo, VERIFY, parent=sid)
    # the worker's own transcript is newer than the parent's: it must not become "the current session"
    w = tmp_path / "projects" / "p" / f"{bad['worker_session_id']}.jsonl"
    w.write_text((tmp_path / "projects" / "p" / "parent.jsonl").read_text().replace(sid, bad["worker_session_id"]))
    os.utime(w, (time.time() + 60,) * 2)
    h = server.session_health()
    assert h["session_id"] == sid
    t = h["stretcher"]["this_session"]
    assert (t["delegated"], t["solved"], t["handed_back"]) == (2, 1, 1)
    assert t["est_saved_usd"] == pytest.approx(good["est_saved_usd"] + bad["est_saved_usd"])
    assert t["opus_tokens_avoided"] == good["tokens_avoided"]
    assert stretcher.totals("someone-else")["delegated"] == 0
