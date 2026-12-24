"""The open-session runner: its rules, and a rehearsal with the real `claude` and `reckon-proxy` against a fake API on
this machine. Free. The rehearsal is skipped where either command is missing."""
import hashlib
import json
import os
import random
import re
import shutil
import subprocess
import sys
import time
from itertools import product
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "evals"))

import open_session as o  # noqa: E402
import stretcher_ab as ab  # noqa: E402
from fake_api import FakeApi, Step  # noqa: E402

PROXY = os.environ.get("RECKON_PROXY_BIN") or shutil.which("reckon-proxy")
JOBS = o.schedule(o.pick({})[0])


# ---- the design is the one that was registered ------------------------------------------------------


VALID = ab.REPO / "evals/results/open_session_validation_2026-12-24.json"


def test_the_schedules_are_those_of_addenda_1_and_3():
    text = o.PROTOCOL.read_text()
    tables = re.findall(r"^\| (\d) \| (control|treatment) \| (.+) \|$", text, re.M)
    sessions, todo = o.pick(json.loads(VALID.read_text()))
    validated = o.schedule(sessions)
    assert not todo and len(tables) == 12 and ab.sha(VALID) in text
    for jobs, table in ((JOBS, tables[:6]), (validated, tables[6:])):
        assert len(jobs) == 13
        for k, (n, arm, names) in enumerate(table):
            a, b = jobs[2 * k:2 * k + 2]
            assert (a[0], a[1], b[0], {a[1], b[1]}) == (n, arm, n, set(o.ARMS)) and a[2] == b[2]
            assert [i.split("__")[1] for i in a[2]] == names.replace("*", "").split(", ")
        assert jobs[-1][:2] == ("boundary", "treatment") and len(jobs[-1][2]) == 6
    assert len({i for _, _, ids in validated for i in ids}) == 36


def test_the_text_above_each_addendum_is_unchanged():
    raw = o.PROTOCOL.read_bytes()
    for size, digest in ((5268, "ad198742"), (12925, "c6637cb3"), (17527, "ee8a0b0d")):
        assert hashlib.sha256(raw[:size]).hexdigest().startswith(digest)


def test_the_first_lock_still_holds():
    first = json.loads(o.FIRST_LOCK.read_text())
    assert ab.sha(o.TASKS) == first["tasks"] and o.BUDGET == first["budget_usd"] and ab.MODEL == first["models"]


def test_the_runner_is_the_locked_one():
    lock = json.loads(o.LOCK.read_text())
    assert {f: ab.sha(ab.REPO / f) for f in o.LOCKED} == lock["files"]
    assert ab.sha(o.LOCK) in o.PROTOCOL.read_text() and lock["budget_usd"] == 35.0


def test_a_task_that_fails_its_check_is_replaced_by_the_next_reserve():
    s, done = o.spec(), {}
    sessions, todo = o.pick(done)
    assert len(todo) == 36 and [x["tasks"] for x in sessions] == [x["tasks"] for x in s["sessions"]]
    done = {i: {"ok": True, "builds": True} for i in todo}
    bad = [s["sessions"][0]["tasks"][1], s["sessions"][3]["tasks"][0]]
    done.update({i: {"ok": False, "builds": True} for i in bad})
    assert o.pick(done)[1] == s["reserve"][:2]
    done.update({s["reserve"][0]: {"ok": False, "builds": True}, s["reserve"][1]: {"ok": True, "builds": True}})
    sessions, todo = o.pick(done)
    assert sessions[0]["tasks"][1] == s["reserve"][1] and todo == [s["reserve"][2]]
    done[s["boundary"][0]["id"]] = {"ok": False, "builds": False}
    with pytest.raises(SystemExit, match="boundary"):
        o.pick(done)


# ---- grading ----------------------------------------------------------------------------------------

DJANGO = """test_a (app.tests.T) ... test_b (app.tests.T) ... ok
test_c (app.tests.T) ... skipped 'No yaml library detected'
test_d (app.tests.T)
Does a thing. ... ok
test_e (app.tests.T.test_e) ... test_f (app.tests.U)
Does a thing. ... ok
test_g (app.tests.T) ... expected failure
test_h (app.tests.T) ... ERROR

======================================================================
FAIL: test_a (app.tests.T) (value=1)
----------------------------------------------------------------------
test_c (app.tests.T) ... ok
======================================================================
FAIL: test_f (app.tests.U) [<object object at 0x1>] (n=2)
Does a thing.
"""


def test_a_failure_inside_a_subtest_is_not_read_as_a_pass(tmp_path, monkeypatch):
    names = {n: f"test_{n} (app.tests.{'U' if n == 'f' else 'T'})" for n in "abcdefgh"}
    names["e"] = "test_e (app.tests.T.test_e)"
    row = {"repo": "django/django", "test_patch": "", "FAIL_TO_PASS": json.dumps(list(names.values())),
           "PASS_TO_PASS": json.dumps(["Does a thing.", "test_missing (app.tests.T)"])}
    monkeypatch.setattr(o.gate, "run_tests", lambda *a: DJANGO)
    got = o.gate.statuses(row, tmp_path)
    assert {n for n, t in names.items() if got[t]} == {"b", "d", "g"}
    assert not got["Does a thing."], "one of the two tests with this docstring failed"
    assert not got["test_missing (app.tests.T)"]
    assert o._statuses(row, tmp_path)[names["a"]], "the reader it replaces took test_b's status for test_a's"


# ---- the verdict ------------------------------------------------------------------------------------


def brute(pairs):
    d = [a - b for a, b in pairs if a != b]
    size = sorted(map(abs, d))
    rank = [size.index(abs(x)) + (size.count(abs(x)) + 1) / 2 for x in d]
    seen = sum(r for r, x in zip(rank, d, strict=True) if x > 0)
    all_w = [sum(r for r, s in zip(rank, signs, strict=True) if s) for signs in product((0, 1), repeat=len(d))]
    return min(1.0, 2 * min(sum(w <= seen for w in all_w), sum(w >= seen for w in all_w)) / len(all_w))


def test_wilcoxon_is_exact():
    rng = random.Random(1)
    for n in (1, 5, 9, 11):
        for _ in range(8):
            pairs = [(rng.randint(0, 6), rng.randint(0, 6)) for _ in range(n)]
            assert o.wilcoxon(pairs) == pytest.approx(brute(pairs) if any(a != b for a, b in pairs) else 1.0)
    assert o.wilcoxon([(2 + k, 1) for k in range(30)]) == pytest.approx(2 / 2 ** 30)


def rows(cheap=0.2, unsolved=0, kept=0, crossed=0, redo=0):
    out = []
    tests = {"test_commands": 1, "refused_test_commands": 0, "full_suite_runs": 0}
    done = 0
    for n, (session, arm, ids) in enumerate(JOBS):
        base, total = {"run": f"r{n}", "session": session, "arm": arm}, 0.0
        for k, i in enumerate(ids):
            treated = arm == "treatment" and session != "boundary"
            done += treated
            d = treated and done > kept or (session == "boundary" and k < crossed)
            usd = (cheap if treated else 0.5) + 0.001 * k
            startup = 0.1 if k == 0 else 0.0
            total += usd + startup
            out.append({"kind": "task", **base, "instance_id": i, "startup_usd": startup, "total_usd": usd + startup,
                        **dict.fromkeys(("handover_usd", "worker_usd", "review_usd", "other_usd"), 0.0),
                        "own_work_usd": usd, "claude_code_usd": usd + startup, "delegated": d, "workers": [],
                        "calls": ["solved"] * d, "stop": "", "tests": tests,
                        "after_solved": {**tests, "full_suite_runs": int(done <= kept + redo)} if d else None})
            out.append({"kind": "grade", "run": f"r{n}", "instance_id": i, "green": not (treated and done <= unsolved),
                        "test_edits": False})
        out.append({"kind": "session", **base, "total_usd": total, "wall_s": 1})
    return out


@pytest.mark.parametrize("kw,which,what", [
    ({}, "net_saving", "pass"), ({"cheap": 0.3}, "net_saving", "secondary"), ({"cheap": 0.45}, "net_saving", "fail"),
    ({"unsolved": 1}, "solve_parity", "pass"), ({"unsolved": 2}, "solve_parity", "fail"),
    ({"kept": 5}, "delegation", "pass"), ({"kept": 6}, "delegation", "secondary"), ({"kept": 11}, "delegation", "fail"),
    ({}, "boundary", "pass"), ({"crossed": 1}, "boundary", "secondary"), ({"crossed": 2}, "boundary", "fail"),
    ({"redo": 2}, "post_pass_redo", "pass"), ({"redo": 5}, "post_pass_redo", "secondary"),
    ({"redo": 6}, "post_pass_redo", "fail")])
def test_the_registered_thresholds(kw, which, what):
    r = o.report(rows(**kw))
    assert r["criteria"][which] == what
    assert r["overall"] == what and all(v == "pass" for k, v in r["criteria"].items() if k != which)


def test_startup_counts_in_the_verdict_and_is_left_out_beside_it():
    r = o.report(rows())
    c, t = 6 * (0.1 + 2.5 + 0.01), 6 * (0.1 + 1.0 + 0.01)
    assert r["net_saving"] == round(1 - t / c, 4)
    assert r["decides_nothing"]["saving_with_startup_left_out"] == round(1 - (t - 0.6) / (c - 0.6), 4)


def test_no_result_until_everything_is_in():
    full = rows()
    for cut in (full[:-1], [r for r in full if r != full[1]]):
        with pytest.raises(SystemExit, match="INCOMPLETE"):
            o.report(cut)
    assert "solved" not in json.dumps(o.status(full[:40]))


def test_nothing_paid_starts_without_the_flag_or_a_registered_validation(tmp_path, monkeypatch):
    valid = tmp_path / "valid.json"
    valid.write_text("{}")
    args = ["open_session.py", "run", "rows", "mirrors", str(valid), str(tmp_path / "out.jsonl")]
    monkeypatch.setattr(sys, "argv", args)
    with pytest.raises(SystemExit, match="real money"):
        o.main()
    monkeypatch.setattr(o, "load", lambda p: {})
    monkeypatch.setattr(o, "check_lock", lambda t: None)
    monkeypatch.setattr(o, "run_all", lambda *a: pytest.fail("it started"))
    monkeypatch.setattr(sys, "argv", [*args, "--paid"])
    with pytest.raises(SystemExit, match="dated addendum"):
        o.main()


# ---- what is published ------------------------------------------------------------------------------


def test_a_published_transcript_holds_nothing_private(tmp_path):
    user, home = o.getpass.getuser(), str(Path.home())
    secret = "sk-ant-" + "a1" * 20
    msgs = [("user", f"Fix {home}/x.py, says jo@corp.example.com"),
            ("assistant", [{"type": "thinking", "thinking": "hm", "signature": "SIG"},
                           {"type": "tool_use", "id": "toolu_0123456789ab", "name": "Bash",
                            "input": {"command": "env"}}]),
            ("user", [{"type": "tool_result", "tool_use_id": "toolu_0123456789ab",
                       "content": f"USER={user}\nMY_TOKEN={secret}\nx /private/var/folders/ab/T/z.txt"}]),
            ("assistant", [{"type": "tool_use", "id": "toolu_x", "name": "Read",
                            "input": {"file_path": f"{home}/.claude/settings.json"}}]),
            ("user", [{"type": "tool_result", "tool_use_id": "toolu_x", "content": "model: private"}])]
    raw = tmp_path / "t.jsonl"
    raw.write_text("\n".join(json.dumps({
        "type": r, "sessionId": "12345678-1234-1234-1234-123456789abc", "cwd": home, "requestId": "req_abcdefghij",
        "message": {"role": r, "content": c}}) for r, c in msgs) + '\n{"type":"user","mess')
    out = o.sanitize(raw)
    text = "\n".join(map(json.dumps, out))
    assert o.leaks(raw.read_text()) and not o.leaks(text)
    assert not any(x in text for x in (user, secret, "SIG", "hm", "corp", "model: private", "12345678-"))
    assert [(x["role"], x.get("call")) for x in out] == [("user", None), ("assistant", 1), ("tool", 1),
                                                        ("assistant", 2), ("tool", 2)]
    assert "USER=<env>" in out[2]["text"] and out[4]["text"] == "<withheld: a settings file>"


def test_the_shell_that_starts_it_does_not_reach_the_session(monkeypatch):
    for k in ("CLAUDE_EFFORT", "ANTHROPIC_BASE_URL", "MAX_THINKING_TOKENS", "ENABLE_TOOL_SEARCH", "RECKON_X"):
        monkeypatch.setenv(k, "x")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    env = o.clean_env(CLAUDE_CODE_X="1")
    assert {k for k in env if k.startswith(o.STRIPPED)} <= {*o.AUTH, "CLAUDE_CODE_X"} and "ANTHROPIC_API_KEY" in env


# ---- the rehearsal ----------------------------------------------------------------------------------

real = pytest.mark.skipif(not (shutil.which("claude") and PROXY), reason="needs Claude Code and reckon-proxy")
CALC = "tests/test_calc.py::test_add"


def toy(task, box, _mirrors):
    """A checkout like the harness's, without a clone or an install."""
    shutil.rmtree(box, ignore_errors=True)
    (box / "tests").mkdir(parents=True)
    (box / ".venv/bin").mkdir(parents=True)
    (box / ".venv/bin/python").write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
    (box / ".venv/bin/python").chmod(0o755)
    (box / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    (box / "name.txt").write_text(task["instance_id"])
    (box / "tests/test_calc.py").write_text(
        "import sys\nsys.path.insert(0, '.')\nfrom calc import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n")
    for c in (["init", "-q"], ["add", "calc.py", "name.txt", "tests"], ["commit", "-qm", "task"]):
        subprocess.run([*o.gate.GIT, *c], cwd=box, check=True)
    (box / ".git/info/exclude").write_text(".venv/\n__pycache__/\n")
    return o.gate.run(["git", "rev-parse", "HEAD"], box).strip()


def task(iid):
    return {"instance_id": iid, "repo": "pytest-dev/pytest", "version": "7.0", "base_commit": "x",
            "problem_statement": f"add() subtracts ({iid})", "FAIL_TO_PASS": json.dumps([CALC]), "PASS_TO_PASS": "[]",
            "patch": "", "test_patch": "diff --git a/tests/test_calc.py b/tests/test_calc.py\n"}


@pytest.fixture
def bench(tmp_path, monkeypatch):
    api = FakeApi()
    monkeypatch.setattr(o, "ROOT", tmp_path / "open")
    monkeypatch.setattr(o.gate, "TMP", tmp_path / "tmp")
    monkeypatch.setattr(o.gate, "build", toy)
    monkeypatch.setattr(o, "UPSTREAM", ["--anthropic-upstream", api.url])
    for k in [k for k in os.environ if k.startswith(("ANTHROPIC", "CLAUDE"))]:
        monkeypatch.delenv(k)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "local-fake-key")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("RECKON_PROXY_BIN", PROXY or "")
    ab.STOP.clear()
    yield api
    ab.STOP.clear()
    api.server.shutdown()


def script(after=()):
    """Opus delegates if it has the tool, and else fixes the file. The worker fixes the file."""
    def steps(body):
        fix = [("Read", {"file_path": str(o.work().resolve() / "calc.py")}),
               ("Edit", {"file_path": str(o.work().resolve() / "calc.py"), "old_string": "a - b",
                         "new_string": "a + b"}), Step("Fixed.", output=200)]
        if "opus" in body["model"] and any(t.get("name") == o.dp.TOOL for t in body["tools"]):
            time.sleep(1)  # as a real reply would take, so that Claude Code has written the prompt to disk
            return [(o.dp.TOOL, {"task": f"{CALC} fails; fix add()",
                                 "verify_command": f"python -m pytest -q {CALC}"}), *after, "Done."]
        return fix
    return steps


@real
def test_rehearsal(bench, tmp_path):
    bench.steps = script(after=[("Bash", {"command": "python -m pytest -q"})])
    ids, out = ["toy-1", "toy-2", "toy-3"], tmp_path / "run/out.jsonl"
    jobs = [("1", "control", ids), ("1", "treatment", ids)]
    other = tmp_path / "cfg/projects/-another-window"  # another Claude Code, whose transcript is always the newest
    other.mkdir(parents=True)
    (other / "zzz.jsonl").write_text(json.dumps({"type": "user", "sessionId": "zzz", "cwd": "/", "message": {
        "role": "user", "content": "SECRET PLAN OF ANOTHER WINDOW"}}) + "\n")
    os.utime(other / "zzz.jsonl", (4e9, 4e9))
    o.run_all({i: task(i) for i in ids}, jobs, tmp_path, out)
    got = ab.read_rows(out)
    tasks = [r for r in got if r["kind"] == "task"]
    sessions = {r["arm"]: r for r in got if r["kind"] == "session"}
    assert [(r["arm"], r["instance_id"], r["position"]) for r in tasks] == [
        (a, i, n) for a in o.ARMS for n, i in enumerate(ids, 1)]
    assert all(r["green"] and not r["test_edits"] for r in got if r["kind"] == "grade")
    assert sum(r["kind"] == "grade" for r in got) == 6 and not any(r["kind"] == "failed" for r in got)
    for r in tasks:
        parts = sum(r[k] for k in ("startup_usd", "handover_usd", "worker_usd", "review_usd", "own_work_usd",
                                   "other_usd"))
        assert r["total_usd"] == pytest.approx(parts, abs=1e-5) and r["total_usd"] > 0
        assert abs(r["other_usd"]) < 1e-4, "the meter and the transcripts disagree"
        assert (r["startup_usd"] > 0) == (r["position"] == 1) and r["stop"] == ""
        assert r["delegated"] == (r["arm"] == "treatment")
        if r["delegated"]:
            assert r["calls"] == ["solved"] and r["after_solved"]["test_commands"] == 1
            assert [w["had_the_request"] for w in r["workers"]] == [True]
            assert min(r["worker_usd"], r["handover_usd"], r["review_usd"]) > 0 and r["own_work_usd"] == 0
    for a, s in sessions.items():
        assert s["total_usd"] == pytest.approx(sum(r["total_usd"] for r in tasks if r["arm"] == a), abs=1e-5)
    # each task began with an empty conversation about itself alone, and the control never saw the tool
    assert all(sum(f"({i})" in json.dumps(b["messages"]) for i in ids) == 1 for b in bench.seen)
    assert not any("ANOTHER WINDOW" in json.dumps(b) for b in bench.seen)
    opus = [b for b in bench.seen if "opus" in b["model"]]
    with_tool = [any(t.get("name") == o.dp.TOOL for t in b["tools"]) for b in opus]
    assert not any(with_tool[:9]) and all(with_tool[9:]) and len(opus) == 18
    assert not list((tmp_path / "cfg/projects").glob("*open-work*")) and not list((tmp_path / "open/ready").iterdir())
    # and what would be published is clean
    pub = o.publish(out, tmp_path / "pub", finished=False)
    assert pub == {"published": 9, "withheld": []}
    text = "".join(p.read_text() for p in (tmp_path / "pub").rglob("*") if p.is_file())
    assert not o.leaks(text) and "local-fake-key" not in text and "Fixed." in text
    n = len(bench.seen)
    o.run_all({i: task(i) for i in ids}, jobs, tmp_path, out)  # nothing left to do
    assert len(bench.seen) == n and ab.read_rows(out) == got


@real
def test_a_task_that_hits_a_cap_ends_alone(bench, tmp_path, monkeypatch):
    monkeypatch.setattr(o, "LIMITS", o.stretcher.Limits(3, 3.0, 3))

    def steps(body):
        text = json.dumps(body["messages"])
        if "(toy-1)" in text:
            return [("Bash", {"command": f"echo {k}"}) for k in range(20)]
        if "(toy-2)" in text:
            return [("Bash", {"command": "python -c 'import time; time.sleep(60)'"})]
        return script()(body)

    bench.steps = steps
    ids, out = ["toy-1", "toy-2", "toy-3"], tmp_path / "run/out.jsonl"
    o.run_all({i: task(i) for i in ids}, [("1", "control", ids)], tmp_path, out)
    got = ab.read_rows(out)
    assert [r["stop"] for r in got if r["kind"] == "task"] == ["turn_cap", "time_cap", ""]
    assert [r["green"] for r in got if r["kind"] == "grade"] == [False, False, True]


@real
def test_the_cap_stops_the_whole_test_for_good(bench, tmp_path):
    bench.steps = script()
    out, tasks = tmp_path / "run/out.jsonl", {i: task(i) for i in ("toy-1", "toy-2")}
    jobs = [("1", "control", ["toy-1", "toy-2"])]
    with pytest.raises(SystemExit, match="budget"):
        o.run_all(tasks, jobs, tmp_path, out, budget=0.01)
    assert not bench.seen, "the hold for the longest reply is taken before a call is let through"
    with pytest.raises(SystemExit, match="over and incomplete"):
        o.run_all(tasks, jobs, tmp_path, out, budget=0.01)
    assert o.status(ab.read_rows(out))["faults"] == {"budget": 1}


@real
def test_a_session_that_was_cut_off_runs_again_and_its_cost_is_kept(bench, tmp_path):
    def steps(body):
        if "(toy-2)" in json.dumps(body["messages"]):
            ab.STOP.set()
        return script()(body)

    bench.steps = steps
    out, tasks = tmp_path / "run/out.jsonl", {i: task(i) for i in ("toy-1", "toy-2")}
    jobs = [("1", "control", ["toy-1", "toy-2"])]
    with pytest.raises(SystemExit, match="interrupted"):
        o.run_all(tasks, jobs, tmp_path, out)
    lost = ab.read_rows(out)[-1]
    assert (lost["kind"], lost["why"]) == ("failed", "interrupted") and lost["cost_usd"] > 0
    ab.STOP.clear()
    bench.steps = script()
    o.run_all(tasks, jobs, tmp_path, out)
    s = o.status(ab.read_rows(out))
    assert (s["sessions_done"], s["tasks_done"], s["graded"]) == (1, 2, 2) and s["of_which_lost_usd"] >= 0
    assert len({r["run"] for r in ab.read_rows(out)}) == 2
