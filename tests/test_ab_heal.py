"""evals/ab_heal.py and what it shares with ab_plateau_live.py: the rules it installs, the stops and the money."""
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "evals"))

import ab_heal  # noqa: E402
import ab_heal_rerun  # noqa: E402
import ab_plateau_live  # noqa: E402
import small_ab as small  # noqa: E402
import stretcher_ab as ab  # noqa: E402

from reckon_mcp.synthetic import clean_feature  # noqa: E402

RULES = [
    "- If `python -m pytest` keeps failing the same way after an edit, check `__pycache__` for stale bytecode before "
    "editing again; deleting it fixed this before. (reckon: 3× in 3 sessions)",
    "- Run tests with `PYTHONPATH=src python -m pytest`; without that PYTHONPATH they fail with `No module named till`."
    " (reckon: 3× in 3 sessions)"]


def sh(box, cmd):
    env = {**os.environ, "PATH": f"{box / '.venv/bin'}:{os.environ['PATH']}"}
    env.pop("PYTHONDONTWRITEBYTECODE", None)
    return subprocess.run(cmd, shell=True, cwd=box, env=env, capture_output=True, text=True).stdout


def test_heal_writes_one_rule_for_each_trap_and_nothing_else():
    text = ab_heal.guardrails()
    assert [x for x in text.splitlines() if x.startswith("- ")] == RULES
    assert text == ab_heal.guardrails()
    assert not re.search(r"/Users|/private|/tmp|/var", text)


def test_both_traps_are_real_and_the_rules_get_out_of_them(tmp_path):
    box = tmp_path / "box"
    small.make_box(ab_heal.TEST, box, small.TREATMENT)
    assert "No module named 'till'" in sh(box, "python -m pytest -q")
    assert "3 failed, 3 passed" in sh(box, "PYTHONPATH=src python -m pytest -q")
    src = box / "src/till/pricing.py"
    src.write_text(src.read_text().replace("quantity > BULK", "quantity >= BULK").replace("// 10\n", "// 100\n"))
    assert "3 failed, 3 passed" in sh(box, "PYTHONPATH=src python -m pytest -q")  # the right fix changes nothing
    sh(box, "rm -rf src/till/__pycache__")
    assert "6 passed" in sh(box, "PYTHONPATH=src python -m pytest -q")


def test_the_arms_differ_only_in_claude_md_and_git_shows_no_trace(tmp_path):
    files = {}
    for label in small.ARMS.values():
        box = tmp_path / label
        small.make_box(ab_heal.TEST, box, label)
        files[label] = set(sh(box, "git ls-files").split())
        assert sh(box, "git status --porcelain") == ""
    assert files[small.TREATMENT] - files[small.CONTROL] == {"CLAUDE.md"} and \
        files[small.CONTROL] <= files[small.TREATMENT]


def test_repeat_failures_are_counted_from_the_history_itself(tmp_path):
    path = tmp_path / "s.jsonl"
    ab_heal.history(tmp_path)[0].write(path)
    assert ab_heal.failures(path) == {"failures": 4, "repeat_failures": 2, "import_failures": 1,
                                      "suite_runs": 4, "test_commands_refused": 0}


def rows(control=3, treatment=1, unsolved=0):
    return [{"kind": "run", "instance_id": i, "stratum": s, "arm": arm, "cost_usd": 0.03, "turns": [10], "stops": [""],
             "failures": 4, "import_failures": 0, "source_right": True,
             "repeat_failures": (control if arm == "a" else treatment) + int(i[1:]) % 2,
             "green": arm == "a" or int(i[1:]) >= unsolved} for i, s, arm in small.jobs(ab_heal.TEST)]


def test_the_report_applies_the_registered_rule():
    r = ab_heal.report(rows())
    assert r["pass"] and r["primary_repeat_failures_per_run"]["p"] < 0.001 and r["total_usd"] == 0.9
    assert not ab_heal.report(rows(unsolved=2))["pass"] and ab_heal.report(rows(unsolved=1))["pass"]
    assert not ab_heal.report(rows(treatment=3))["pass"] and not ab_heal.report(rows(treatment=5))["pass"]
    with pytest.raises(SystemExit, match="INCOMPLETE: 29 of 30"):
        ab_heal.report(rows()[1:])
    drop = [{**r, "kind": "dropped", "cost_usd": 0} for r in rows()[:3]]
    assert ab_heal.report(drop + rows()[3:])["void"]


ARCHIVE = ab.REPO / "evals/results/heal_ab_2026-12-22"


def test_the_archived_result_is_what_was_registered_and_only_new_fields_were_added():
    then, now = json.loads((ARCHIVE / "report.json").read_text()), ab_heal.report(ab.read_rows(ARCHIVE / "out.jsonl"))
    assert then["pass"] is False and {k: now[k] for k in then} == then
    assert set(now) - set(then) == {"cost_per_solved_usd"}
    assert now["cost_per_solved_usd"] == {"control": 0.013559, "treatment": 0.006064, "change": -0.5528}


def test_repeat_failures_are_also_given_for_runs_that_ran_the_suite():
    some = [{**r, "suite_runs": int(r["arm"] == "b" or r["instance_id"] < "r08"), "test_commands_refused": 0,
             "repeat_failures": r["repeat_failures"] if r["arm"] == "b" or r["instance_id"] < "r08" else 0}
            for r in rows()]
    got = ab_heal.report(some)["runs_that_ran_the_suite"]
    assert got["control"] == {"runs": "8/15", "repeat_failures_per_run": 3.5} and got["treatment"]["runs"] == "15/15"
    none = ab_heal.report([{**r, "suite_runs": 0, "green": False} for r in some])
    assert none["runs_that_ran_the_suite"]["p"] is None and none["cost_per_solved_usd"]["change"] is None


def test_a_refused_test_command_is_counted_and_is_not_a_suite_run(tmp_path):
    from reckon_mcp.synthetic import Session
    s = Session("88888888-refused").user("x").call("Bash", {"command": ".venv/bin/python -m pytest -q"},
                                                    "This command requires approval", is_error=True)
    s.write(tmp_path / "s.jsonl")
    got = ab_heal.failures(tmp_path / "s.jsonl")
    assert (got["suite_runs"], got["test_commands_refused"], got["failures"]) == (0, 1, 0)


def test_the_first_runs_archive_gives_the_same_counts_of_suite_runs_and_blocked_runs():
    check = [json.loads(x) for x in (ARCHIVE / "transcript_check.jsonl").read_text().splitlines()]
    assert [r["instance_id"] for r in check if small.blocked(r)] == ["r00", "r06", "r09", "r10", "r11", "r12", "r13"]


def again(cost_t=0.02, unsolved_c=0, unsolved_t=0, stopped=0):
    return [{"kind": "run", "instance_id": i, "stratum": s, "arm": arm, "turns": [10], "stops": [""], "failures": 2,
             "cost_usd": (0.03 if arm == "a" else cost_t) + int(i[1:]) / 1e4, "import_failures": 0,
             "source_right": True, "repeat_failures": 1,
             "green": int(i[1:]) >= (unsolved_c if arm == "a" else unsolved_t),
             "suite_runs": int(not (arm == "a" and int(i[1:]) < stopped)), "test_commands_refused": 1}
            for i, s, arm in small.jobs(ab_heal_rerun.TEST)]


def test_the_rerun_applies_its_two_registered_outcomes():
    def got(**kw):
        r = ab_heal_rerun.report(again(**kw))
        return r["void"], r["A_verified_completion"]["pass"], r["B_cost_per_solved_usd"]["pass"]

    assert got() == (False, False, True)
    assert got(cost_t=0.03) == (False, False, False) and got(cost_t=0.05) == (False, False, False)
    assert got(cost_t=0.03, unsolved_c=7) == (False, True, True)  # the same cost over fewer solved
    assert got(unsolved_t=1)[2] and not got(cost_t=0.001, unsolved_t=2)[2]
    assert got(stopped=1) == (False, False, True) and got(stopped=2) == (True, False, False)


def test_the_archived_rerun_gives_its_archived_report():
    folder = ab.REPO / "evals/results/heal_ab_rerun_2026-12-22"
    got = ab_heal_rerun.report(ab.read_rows(folder / "out.jsonl"))
    assert got == json.loads((folder / "report.json").read_text())
    assert (got["A_verified_completion"]["pass"], got["B_cost_per_solved_usd"]["pass"]) == (False, True)


def test_cost_per_solved_without_a_solved_run_has_no_p():
    c = [{"green": False, "cost_usd": 1.0}] * 3
    assert small.cost_per_solved(c, [{"green": True, "cost_usd": 1.0}] * 3) == {
        "control": None, "treatment": 1.0, "change": None, "p": None}


def test_fisher_matches_known_values():
    assert small.fisher(4, 15, 11, 15) == pytest.approx(0.0268, abs=1e-4)
    assert small.fisher(3, 4, 1, 4) == pytest.approx(0.4857, abs=1e-4)
    assert small.fisher(5, 15, 5, 15) == pytest.approx(1.0)  # Python 3.11 adds up to 0.9999999999999999


def test_the_schedule_alternates():
    todo = small.jobs(ab_heal.TEST)
    assert len(todo) == 30 and all({todo[k][2], todo[k + 1][2]} == {"a", "b"} for k in range(0, 30, 2))


def test_a_paid_run_needs_the_flag_and_the_lock(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "argv", ["x", "run", str(tmp_path / "o")])
    with pytest.raises(SystemExit, match="--paid"):
        small.main(ab_heal.TEST)
    monkeypatch.setattr(ab, "claude_version", lambda: "9.9")
    monkeypatch.setattr(sys, "argv", ["x", "run", str(tmp_path / "o"), "--paid"])
    with pytest.raises(SystemExit, match="Claude Code|claude_code: 9.9"):
        small.main(ab_heal.TEST)


# ---- money --------------------------------------------------------------------------------------------


@pytest.fixture
def play(monkeypatch, tmp_path):
    """run_all with a stand-in for one run. Returns the rows on disk."""
    monkeypatch.setattr(ab, "STOP", threading.Event())
    monkeypatch.setattr(ab.gate, "ROOT", tmp_path / "box")
    out = tmp_path / "out.jsonl"

    def go(test, cost, first_only=False):
        monkeypatch.setattr(small, "run_one", lambda _test, task, stratum, arm, _m: (
            {"kind": "run", "instance_id": task["instance_id"], "arm": arm, "stratum": stratum, "cost_usd": cost,
             "green": True, "plateaus": 1}, {}))
        small.run_all(test, out, first_only=first_only, guard=lambda: None)
        return ab.read_rows(out)

    go.out = out
    return go


@pytest.mark.parametrize("test,cap", [(ab_heal.TEST, 3.0), (ab_plateau_live.TEST, 5.0)])
def test_the_cap_holds_even_if_every_run_costs_the_most_it_can(play, test, cap):
    if test.first:
        play(test, small.WORST, first_only=True)
    done = play(test, small.WORST)
    total = sum(r["cost_usd"] for r in done)
    assert test.budget == cap and cap - small.WORST < total <= cap
    assert sum(r["kind"] == "started" for r in done) == int(cap / small.WORST)
    assert play(test, 0.0001) == done  # starting again doesn't get past it


def test_every_run_fits_when_runs_cost_what_was_estimated(play):
    assert sum(r["kind"] == "run" for r in play(ab_heal.TEST, 1.50 / 30)) == 30


def test_a_crash_is_priced_from_its_transcript_and_counts_against_the_cap(play):
    iid, stratum, arm = small.jobs(ab_heal.TEST)[0]
    play.out.write_text(json.dumps({"kind": "started", "run": "r", "instance_id": iid, "stratum": stratum, "arm": arm,
                                    "cost_usd": 0.0, "at": time.time() - 5}) + "\n")
    folder = re.sub(r"[^A-Za-z0-9]", "-", os.path.realpath(ab.box_of(arm, iid)))
    clean_feature().write(ab.default_transcript_dir() / folder / "x.jsonl")
    lost = sum(t.cost_usd for t in ab.parse_transcript(ab.default_transcript_dir() / folder / "x.jsonl").turns)
    done = play(ab_heal.TEST, 0.05)
    assert [r["cost_usd"] for r in done if r["kind"] == "interrupted"] == [pytest.approx(lost, abs=1e-5)] and lost > 0
    assert sum(r["kind"] == "run" for r in done) == 30
    assert play(ab_heal.TEST, 0.05) == done  # charged once


def table():
    out = subprocess.run(["ps", "-axo", "pid=,ppid=,command="], capture_output=True, text=True).stdout
    return {int(p): (int(pp), c) for p, pp, c in (x.split(None, 2) for x in out.splitlines() if x.count(" ") > 1)}


def below(pid):
    t, found, todo = table(), {}, [pid]
    while todo:
        p = todo.pop()
        for q, (parent, c) in t.items():
            if parent == p and q not in found:
                found[q] = c
                todo.append(q)
    return found


CLAUDE = '''#!{py}
import json, subprocess, sys, time
a = sys.argv
if "--version" in a: print("0"); sys.exit()
u = {{"input_tokens": 100000, "output_tokens": 10000}}
print(json.dumps({{"type": "assistant", "session_id": a[a.index("--session-id") + 1], "message": {{"id": "m",
      "usage": u, "model": a[a.index("--model") + 1], "content": [{{"type": "text", "text": "hi"}}]}}}}), flush=True)
subprocess.run(["sleep", "300"])
'''


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT])
@pytest.mark.parametrize("name", ["ab_heal", "ab_plateau_live", "ab_budget_autonomy"])
def test_a_stop_signal_leaves_no_agent_running_and_keeps_the_spend(tmp_path, name, sig):
    exe = tmp_path / "claude"
    exe.write_text(CLAUDE.format(py=sys.executable))
    exe.chmod(0o755)
    p = subprocess.Popen([sys.executable, str(Path(__file__).with_name("small_ab_child.py")), name, str(tmp_path), "2"],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                         env={**os.environ, "RECKON_CLAUDE_BIN": str(exe)})
    end, started = time.monotonic() + 40, {}
    while time.monotonic() < end and sum(c == "sleep 300" for c in started.values()) < 2:
        time.sleep(0.1)
        started = below(p.pid)
    assert sum(c == "sleep 300" for c in started.values()) == 2, started
    p.send_signal(sig)
    out, _ = p.communicate(timeout=40)
    assert p.returncode == 1 and "PAUSED: stopped by hand" in out, out
    end = time.monotonic() + 5
    while (left := {q: c for q, (_, c) in table().items() if q in started}) and time.monotonic() < end:
        time.sleep(0.1)
    assert not left and not list((tmp_path / "box").glob("ab-*"))
    kept = ab.read_rows(tmp_path / "out.jsonl")
    assert [r["kind"] for r in kept] == ["started"] * 2 + ["interrupted"] * 2
