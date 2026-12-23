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
    # 2 turns: 2 x (1000 in, 500 out, 20,000 cache reads) at Opus prices, against the reported cost
    assert r["est_baseline_usd"] == pytest.approx(2 * (1000 * 4 + 500 * 20 + 20000 * 0.2) / 1e6)
    assert r["worker_usd"] == pytest.approx(0.004) and r["tokens_avoided"] == 3000
    # nobody said what the main session spent, so no saving is claimed
    assert r["net_saved_usd"] is r["orchestrator_overhead_usd"] is None and r["net_covers"] == "unknown"
    assert r["receipt"] == ("Reckon Stretcher: solved on Haiku in 2 turns ($0.004 worker, vs est. $0.036 on Opus "
                            "alone); the main session's own cost isn't known yet, so no saving is claimed")
    log = json.loads((tmp_path / "log.json").read_text())
    assert log["worker"] == "1" and "--strict-mcp-config" in log["args"]
    assert not any("dangerously" in a or "bypass" in a for a in log["args"])


def test_a_worker_that_only_says_it_is_done_is_escalated(repo, plan):
    plan({"say": "All tests pass now."})
    r = stretch(TASK, repo, VERIFY)
    assert (r["status"], r["reason"]) == ("escalated", "check_failed")
    assert r["net_saved_usd"] is None and r["tokens_avoided"] == 0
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
    threading.Timer(3, cancel.set).start()
    assert stretch(TASK, repo, VERIFY, cancel=cancel)["reason"] == "cancelled"
    with pytest.raises(StretchError, match="before a worker started"):  # already set: nothing is spent
        stretch(TASK, repo, VERIFY, cancel=cancel)


def test_solved_tells_the_caller_to_conclude_and_not_redo_the_work(repo, plan):
    plan(FIX, {"say": "Fixed the sign."})
    r = stretch(TASK, repo, VERIFY)
    assert r["status"] == "solved" and "flags" not in r
    for part in ("Conclude in this reply", "inspect it here once, without `git diff`", "Do not re-run the tests",
                 "do not rewrite a passing fix", "do not run the entire test suite",
                 "unless the diff shows a concrete defect"):
        assert part in r["next"]


def test_a_passing_fix_with_a_sensitive_line_needs_a_review_and_saves_nothing(repo, plan):
    risky = {"edit": ["calc.py", "def add", "import requests_stub  # noqa\n\n\ndef get(s, u):\n"
                      "    return s.get(u, verify=False)\n\n\ndef add"]}
    (repo / "requests_stub.py").write_text("")
    plan(FIX, risky, {"say": "Fixed."})
    r = stretch(TASK, repo, VERIFY, parent="p")
    assert (r["status"], r["check"], r["flags_total"]) == ("needs_review", "passed", 1)
    (flag,) = r["flags"]
    assert (flag["rule"], flag["file"]) == ("tls_verification", "calc.py")
    assert flag["text"] == "+    return s.get(u, verify=False)" and "certificate" in flag["reason"]
    assert "conclude" not in r["next"] and "Judge each one" in r["next"] and "Tell the user" in r["next"]
    assert r["tokens_avoided"] == 0
    assert "needs a security review (tls_verification); no saving counted" in r["receipt"]
    t = stretcher.totals("p")
    assert (t["delegated"], t["solved"], t["needs_review"], t["handed_back"]) == (1, 0, 1, 0)
    assert t["net_saved_usd"] == -r["worker_usd"] < 0 and t["opus_tokens_avoided"] == 0
    assert "verify=False" in (repo / "calc.py").read_text()  # left for the reviewer


def test_flagged_work_without_a_check_says_so_and_a_failed_worker_is_still_handed_back(repo, plan):
    risky = {"edit": ["calc.py", "def add", "OPTS = dict(shell=True)\n\n\ndef add"]}
    plan(risky, {"say": "Done."})
    r = stretch("In calc.py, add(1, 2) should return 3", repo)
    assert r["status"] == "needs_review" and r["check"].startswith("none was given")
    git(repo, "checkout", "-q", "calc.py")
    r = stretch(TASK, repo, VERIFY)
    assert (r["status"], r["reason"]) == ("escalated", "check_failed")


def test_many_flags_are_cut_but_counted(repo, plan):
    lines = "\n".join(f"A{i} = dict(shell=True)" for i in range(40))
    plan(FIX, {"edit": ["calc.py", "def add", f"{lines}\n\n\ndef add"]}, {"say": "Done."})
    r = stretch(TASK, repo, VERIFY)
    assert (len(r["flags"]), r["flags_total"]) == (stretcher.MAX_FLAGS, 40)


def test_the_scan_reads_file_names_whatever_the_users_git_settings(repo, plan):
    git(repo, "config", "diff.noprefix", "true")
    plan(FIX, {"edit": ["calc.py", "def add", "OPTS = dict(shell=True)\n\n\ndef add"]}, {"say": "Done."})
    assert stretch(TASK, repo, VERIFY)["flags"][0]["file"] == "calc.py"


def test_no_check_is_reported_as_unverified_and_saves_nothing(repo, plan):
    plan(FIX)
    r = stretch(TASK, repo)
    assert (r["status"], r["tier"]) == ("unverified", "sonnet")
    assert "unchecked" in r["receipt"] and "no saving counted" in r["receipt"]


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
    # the session on disk doesn't show these calls: no credit for either, and both workers count as spent
    assert t["overhead_unknown"] == 2 and t["est_baseline_usd"] == 0
    assert t["net_saved_usd"] == pytest.approx(-good["worker_usd"] - bad["worker_usd"])
    assert t["opus_tokens_avoided"] == good["tokens_avoided"]
    assert stretcher.totals("someone-else")["delegated"] == 0


def test_a_haiku_worker_is_handed_back_before_the_long_prompt_price(repo, plan):
    big = "x" * 30_000  # about 10,000 tokens
    plan({"prompt": 60_000}, {"bash": ["git status", big, False]}, {"sleep": 0.1}, {"prompt": 76_000},
         {"bash": ["git diff", big, False]}, {"sleep": 30}, FIX)
    t0 = time.monotonic()
    r = stretch(TASK, repo, VERIFY)
    assert (r["status"], r["reason"], r["turns"]) == ("escalated", "context_cap", 2)
    assert time.monotonic() - t0 < 10 and "higher long-prompt price" in r["handoff"] and "nothing saved" in r["receipt"]


def test_the_context_guard_leaves_finished_small_and_flat_priced_workers_alone(repo, plan, monkeypatch):
    plan({"prompt": 60_000}, FIX, {"prompt": 98_000}, {"say": "Done."})  # over the line, but it has finished
    assert stretch(TASK, repo, VERIFY)["status"] == "solved"
    git(repo, "checkout", "-q", "calc.py")
    monkeypatch.setenv("RECKON_STRETCH_MODEL", "claude-sonnet-5-6")  # one price at any size
    plan({"prompt": 300_000}, FIX, {"say": "Done."})
    assert stretch(TASK, repo, VERIFY)["status"] == "solved"
    limits = [stretcher.context_limit(m) for m in ("claude-haiku-5-5", "claude-haiku-5-5-20261001",
                                                  "claude-sonnet-5-6", "claude-opus-5-6", "unknown")]
    assert limits == [85_000, 85_000, 0, 0, 0]


def test_files_can_be_put_back_on_a_hand_back(repo, plan):
    (repo / "notes.txt").write_text("mine, untracked")
    (repo / "calc.py").write_text("def add(a, b):\n    return a - b  # my unsaved work\n")
    git(repo, "add", "calc.py")
    (repo / "new").mkdir()
    before = {p: p.read_text() for p in repo.rglob("*") if p.is_file() and ".git/" not in str(p)}
    index = git(repo, "diff", "--cached")
    plan({"edit": ["calc.py", "a - b", "a * b"]}, {"write": ["new/[x].py", "junk"]},
         {"touch": ["notes.txt", "changed"]}, {"say": "Done."})
    r = stretch(TASK, repo, VERIFY, restore_on_handback=True)
    assert (r["reason"], r["restored"]) == ("check_failed", True)
    after = {p: p.read_text() for p in repo.rglob("*") if p.is_file() and not {".git", "__pycache__"} & set(p.parts)}
    assert after == before and git(repo, "diff", "--cached") == index
    assert "have been undone" in r["handoff"] and "a * b" in r["handoff"]  # the diff survives
    plan({"edit": ["calc.py", "a - b", "a * b"]}, {"say": "Done."})
    assert not stretch(TASK, repo, VERIFY)["restored"] and "a * b" in (repo / "calc.py").read_text()


def test_a_solved_task_is_never_undone(repo, plan):
    plan(FIX, {"say": "Done."})
    assert stretch(TASK, repo, VERIFY, restore_on_handback=True)["status"] == "solved"
    assert "a + b" in (repo / "calc.py").read_text()


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


def test_a_check_can_be_cancelled_and_leaves_nothing_running(repo, plan, tmp_path):
    pid = tmp_path / "pid"
    (repo / "tests/test_slow.py").write_text(
        f"import os, time\n\n\ndef test_slow():\n    open({str(pid)!r}, 'w').write(str(os.getpid()))\n"
        "    if 'a + b' in open('calc.py').read():\n        time.sleep(60)\n")  # only in the run after the work
    cancel = threading.Event()

    def when_running():
        while "a + b" not in (repo / "calc.py").read_text():
            time.sleep(0.05)
        pid.unlink(missing_ok=True)  # the run before the work's
        while not (pid.exists() and pid.read_text()):
            time.sleep(0.05)
        cancel.set()

    threading.Thread(target=when_running, daemon=True).start()
    plan(FIX, {"say": "Done."})
    t0 = time.monotonic()
    r = stretch(TASK, repo, VERIFY.replace("test_calc", "test_slow"), cancel=cancel)
    assert r["reason"] == "cancelled" and time.monotonic() - t0 < 20 and not alive(int(pid.read_text()))


def test_closing_the_server_takes_the_worker_down(repo, plan, tmp_path):
    plan({"bash": ["git status", "", False]}, {"sleep": 60})
    code = ("import sys, threading, time; from reckon_mcp import server, stretcher; import signal; "
            "signal.signal(signal.SIGTERM, server._quit); "
            "threading.Thread(target=stretcher.stretch, args=sys.argv[1:4], daemon=True).start()\n"
            "while not stretcher._LIVE: time.sleep(0.05)\n"
            "time.sleep(1); print(next(iter(stretcher._LIVE)).pid, flush=True); time.sleep(60)")
    p = subprocess.Popen([sys.executable, "-c", code, TASK, str(repo), VERIFY], stdout=subprocess.PIPE, text=True)
    worker = int(p.stdout.readline())
    assert alive(worker)
    p.terminate()
    assert p.wait(timeout=10) == 128 + 15
    for _ in range(50):
        if not alive(worker):
            break
        time.sleep(0.1)
    assert not alive(worker)


def test_money_spent_before_an_error_is_still_counted(repo, plan, tmp_path, monkeypatch):
    def broken(*a, **k):
        sid = json.loads((tmp_path / "log.json").read_text())["args"]
        sid = sid[sid.index("--session-id") + 1]
        s = clean_feature()
        s.write(tmp_path / "projects" / "p" / f"{sid}.jsonl")
        raise StretchError("git diff failed")

    monkeypatch.setattr(stretcher, "diff", broken)
    plan(FIX, {"say": "Done."})
    with pytest.raises(StretchError):
        stretch(TASK, repo, VERIFY, parent="me")
    t = stretcher.totals("me")
    assert t["handed_back"] == 1 and t["worker_usd"] > 0 and t["net_saved_usd"] == -t["worker_usd"]


def test_a_total_spending_limit_refuses_the_next_worker(repo, plan, monkeypatch):
    monkeypatch.setenv("RECKON_STRETCH_MAX_USD", "0.003")
    plan({"say": "One."}, {"say": "Two."})  # $0.004
    assert stretch(TASK, repo, VERIFY)["status"] == "escalated"
    with pytest.raises(StretchError, match="already spent"):
        stretch(TASK, repo, VERIFY)
    assert stretcher.totals()["delegated"] == 1


def test_an_old_failure_in_the_check_does_not_hand_back_a_correct_fix(repo, plan, tmp_path):
    """Two of the three hand-backs in the second delegation probe were this."""
    with open(repo / "tests/test_calc.py", "a") as f:
        f.write("\n\ndef test_old():\n    assert add('a', 'b') == 'nope'\n")
    plan(FIX, {"say": "Fixed."})
    r = stretch("Make test_add pass.", repo, VERIFY, files=["calc.py"])
    assert r["status"] == "solved" and r["tests"] == {
        "verdict": "passed_except_known", "baseline_failed": 2, "post_worker_failed": 1, "new_failures": 0,
        "fixed": ["tests/test_calc.py::test_add"], "failed_before_too": ["tests/test_calc.py::test_old"],
        "detail": "every test the task names passes now; what still fails had failed before the work started"}
    assert r["changed"] == ["calc.py +1 -1: add"]
    prompt = json.loads((tmp_path / "log.json").read_text())["args"][1]
    assert "Leave them alone: tests/test_calc.py::test_old" in prompt and "assert add(1, 2) == 3" in prompt
    # nobody named a test: it's for the main model to say whether the other one belongs to the task
    git(repo, "checkout", "-q", "calc.py")
    r = stretch("calc.py should add its arguments", repo, VERIFY)
    assert (r["status"], r["tests"]["verdict"]) == ("unverified", "undecided") and "Look only at the tests" in r["next"]


def test_a_fix_that_breaks_another_test_is_still_handed_back(repo, plan):
    with open(repo / "tests/test_calc.py", "a") as f:
        f.write("\n\ndef test_zero():\n    assert add(5, 5) == 0\n")
    plan(FIX, {"say": "Fixed."})
    r = stretch(TASK, repo, VERIFY)
    assert (r["status"], r["reason"]) == ("escalated", "check_failed")
    assert "it broke tests that passed before" in r["handoff"] and "test_zero" in r["handoff"]


def test_the_worker_gets_the_users_request_and_a_vague_sentence_is_settled_by_the_failing_test(repo, plan, tmp_path):
    plan(FIX, {"say": "Fixed."})
    r = stretch("Sort it out.", repo, VERIFY, request="Adding two numbers gives the wrong sign.")
    prompt = json.loads((tmp_path / "log.json").read_text())["args"][1]
    assert r["status"] == "solved" and "gives the wrong sign" in prompt and "calc.py" in prompt
    # one sentence can't hide what the request is about
    r = stretch("Make test_add pass.", repo, VERIFY, request="There's a CSRF hole in the cart.")
    assert r["status"] == "keep" and "CSRF" in r["reason"]


def test_a_check_that_cannot_start_costs_nothing_and_a_slow_one_must_pass_outright(repo, plan, tmp_path, monkeypatch):
    with pytest.raises(StretchError, match="couldn't start"):
        stretch(TASK, repo, "./missing/pytest -q")
    assert not (tmp_path / "log.json").exists() and stretcher.totals()["delegated"] == 0
    monkeypatch.setattr(stretcher, "BASELINE_TIMEOUT_S", 0.01)
    plan(FIX, {"say": "Fixed."})
    r = stretch(TASK, repo, VERIFY)
    assert (r["status"], r["tests"]["verdict"]) == ("solved", "passed")


def test_the_gate_reads_the_code_around_a_change(repo, plan):
    """The changed line alone looks harmless; the check it removes was what made the next one safe."""
    safe = ("from pathlib import Path\n\nBASE = Path('/srv')\n\n\ndef get(request):\n"
            "    p = (BASE / request.GET['f']).resolve()\n"
            "    ok = p.is_relative_to(BASE)\n    return open(p) if ok else None\n")
    (repo / "files.py").write_text(safe)
    plan(FIX, {"edit": ["files.py", "p.is_relative_to(BASE)", "True"]}, {"say": "Fixed."})
    r = stretch(TASK, repo, VERIFY)
    assert r["status"] == "needs_review" and {f["rule"] for f in r["flags"]} == {"path_traversal"}
    assert any("open(p)" in f["text"] for f in r["flags"])
