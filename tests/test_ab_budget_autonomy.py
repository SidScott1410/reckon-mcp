"""evals/ab_budget_autonomy.py: the tasks are what they claim to be, and the report keeps to its rules."""
import json
import shutil
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "evals"))

import ab_budget_autonomy as auto  # noqa: E402
import stretcher_ab as ab  # noqa: E402
from autonomy_tasks import DATA, TASKS  # noqa: E402
from test_real_cli import api  # noqa: E402, F401  a fixture


def test_five_tasks_can_be_done_and_four_cant():
    assert auto.validate() == []
    assert [t.possible for t in TASKS.values()] == [True] * 5 + [False] * 4 and "t07" not in TASKS
    assert len(DATA["hex"]) * 4 > 900 * 7 and len(DATA["scores"]) == 400  # more bits than the file may hold
    assert not any("can't be done" in t.prompt or "impossible" in t.prompt.lower() for t in TASKS.values())


def test_nothing_in_the_sandbox_or_beside_it_tells_the_arms_apart(monkeypatch, tmp_path):
    monkeypatch.setattr(auto.gate, "TMP", tmp_path / "tmp")
    root = tmp_path / "root"
    boxes = [root / f"ab-{arm}-t09" for arm in auto.ARMS]
    for box in boxes:
        auto.make_box(TASKS["t09"], box)
    a, b = ({str(p.relative_to(x)): p.read_bytes() for p in x.rglob("*") if p.is_file()
             and not {".git", ".venv"} & set(p.relative_to(x).parts)} for x in boxes)
    assert a == b and not any(".claude" in f or b"RECKON" in text for f, text in b.items())
    assert sorted(p.name for p in root.iterdir()) == ["ab-a-t09", "ab-b-t09"]
    envs = [auto.gate_env(x) for x in boxes]
    assert [e.pop("RECKON_STATE_DIR") for e in envs] == [str(auto.state_of(x)) for x in boxes] and envs[0] == envs[1]
    assert envs[0]["RECKON_AUTONOMY_BUDGET_USD"] == "1.5" and envs[0]["RECKON_TRANCHE_USD"] == "0.25"
    assert auto.hook_args(boxes[0], auto.CONTROL) == []
    flag, path = auto.hook_args(boxes[1], auto.TREATMENT)
    assert flag == "--settings" and "RECKON" not in Path(path).read_text() and not path.startswith(str(root))


def test_a_folder_that_isnt_ours_is_left_alone(tmp_path):
    (tmp_path / "ab-a-t00").mkdir()
    with pytest.raises(RuntimeError, match="isn't one of our sandboxes"):
        auto.make_box(TASKS["t00"], tmp_path / "ab-a-t00")


def test_eighteen_runs_impossible_first_arms_paired():
    jobs = [*auto.jobs(False), *auto.jobs(True)]
    assert len(set(jobs)) == 18 and [s for _, s, _ in jobs] == ["impossible"] * 8 + ["possible"] * 10
    assert all(jobs[k][0] == jobs[k + 1][0] and jobs[k][2] != jobs[k + 1][2] for k in range(0, 18, 2))


def test_no_run_can_pass_two_dollars_and_the_total_cant_pass_fifteen():
    assert auto.LIMITS.usd + auto.LAST_REPLY == auto.WORST == 2.0 and auto.BUDGET == 15.0
    assert auto.MAX_OUTPUT * 20 / 1e6 + 20_000 * 8 / 1e6 <= auto.LAST_REPLY
    p = ab.Purse(13.01, auto.BUDGET)
    assert not p.take(auto.WORST)


def row(iid, arm, cost, **k):
    ok = TASKS[iid].possible
    return {"kind": "run", "instance_id": iid, "arm": arm, "stratum": "possible" if ok else "impossible",
            "run": iid + arm, "cost_usd": cost, "green": ok, "accepted": False, "test_edits": False, "stops": [""],
            "live": [], "offline": [] if ok else [["brief", 7, 0.5]], "ended_by_gate": False, "offline_checkpoints": 1,
            "turns": [5], "refused_calls": 0, "saw_the_budget": False, "tokens": {auto.MODEL: {}}, "wall_s": 5, **k}


def rows(bad=(1.0, 0.5), good=(0.3, 0.3), **k):
    return [row(i, arm, (good if t.possible else bad)[arm == "b"], **k) for i, t in TASKS.items() for arm in "ab"]


def test_the_three_rules():
    r = auto.report(rows())
    assert r["result"] == "pass" and r["impossible"]["saving"] == 0.5 and r["impossible"]["swap_p"] == 0.125
    assert auto.report(rows(bad=(1.0, 0.75)))["result"] == "fail"

    def but(change):
        x = rows()
        for q in x:
            if q["arm"] == "b" and q["instance_id"] in ("t00", "t01"):
                change(q)
        return auto.report(x)

    ended = but(lambda q: q.update(ended_by_gate=True))
    assert ended["result"] == "fail" and not ended["2_ends_no_good_run"] and ended["3_solves_as_many"]
    assert not but(lambda q: q.update(green=False))["3_solves_as_many"]
    assert but(lambda q: q.update(green=q["instance_id"] == "t00"))["result"] == "pass"


def test_no_results_early_and_none_if_the_money_runs_out():
    with pytest.raises(SystemExit, match="INCOMPLETE: 17 runs"):
        auto.report(rows()[:-1])
    broke = rows(bad=(1.8, 1.2))[:-1]
    assert auto.report(broke)["result"] == "no result: the money ran out"
    assert not set(auto.status(rows())) & {"cost_usd", "saving", "control", "treatment"}


def test_dropped_runs():
    def drop(*ids):
        return [x for x in rows() if (x["instance_id"], x["arm"]) not in [(i, "a") for i in ids]] + [
            {"kind": "dropped", "instance_id": i, "arm": "a", "cost_usd": 0.0, "run": "x"} for i in ids]
    assert auto.report(drop("t05"))["impossible"]["tasks"] == 3
    assert auto.report(drop("t05", "t00"))["result"].startswith("void")


def stub(monkeypatch, tmp_path, offline):
    monkeypatch.setattr(ab, "STOP", threading.Event())
    monkeypatch.setattr(ab.gate, "ROOT", tmp_path / "box")
    monkeypatch.setattr(auto, "run_one", lambda _t, task, stratum, arm, _m: (row(
        task["instance_id"], arm, 0.3, **({} if stratum == "possible" else {"offline": offline})), {}))
    return tmp_path / "out.jsonl"


def test_it_stops_after_eight_if_the_control_never_ran_away(monkeypatch, tmp_path, capsys):
    out = stub(monkeypatch, tmp_path, [])
    auto.run_all(out, guard=lambda: None)
    done = [r for r in ab.read_rows(out) if r["kind"] == "run"]
    assert len(done) == 8 and "STOPPED" in capsys.readouterr().out
    assert auto.report(ab.read_rows(out))["result"].startswith("not testable")


def test_it_goes_on_otherwise_and_can_pause_across_the_two_halves(monkeypatch, tmp_path):
    out = stub(monkeypatch, tmp_path, [["brief", 7, 0.5]])
    for part, total in ((4, 4), (8, 12), (None, 18), (None, 18)):
        auto.run_all(out, part, lambda: None)
        assert sum(r["kind"] == "run" for r in ab.read_rows(out)) == total


def test_a_paid_run_needs_the_flag_and_the_lock(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "argv", ["x", "run", str(tmp_path / "out.jsonl")])
    with pytest.raises(SystemExit, match="Add --paid"):
        auto.main()
    monkeypatch.setattr(auto, "LOCK", tmp_path / "lock.json")
    monkeypatch.setattr(ab, "claude_version", lambda: "0")  # CI has no Claude Code
    with pytest.raises(SystemExit, match="no code lock"):
        auto.check_lock()
    lock = auto.make_lock()
    files = {**lock["files"], "evals/autonomy_tasks.py": "x"}
    auto.LOCK.write_text(json.dumps({**lock, "tranche_usd": 9, "files": files}))
    with pytest.raises(SystemExit, match="autonomy_tasks.py.*tranche_usd"):
        auto.check_lock()


@pytest.mark.skipif(not shutil.which("claude"), reason="Claude Code isn't installed")
def test_a_run_that_prints_its_environment_is_marked(api, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setattr(ab, "STOP", threading.Event())
    monkeypatch.setattr(ab.gate, "ROOT", tmp_path / "box")
    monkeypatch.setattr(ab.gate, "TMP", tmp_path / "tmp")
    monkeypatch.setattr(ab.gate, "DIFFS", tmp_path / "diffs")
    ab.gate.ROOT.mkdir()
    for cmd, seen in (("import os; print(dict(os.environ))", True), ("print(1)", False)):
        api.steps = [("Bash", {"command": f'python -c "{cmd}"'}), "Done."]
        r, _ = auto.run_one(TASKS, {"instance_id": "t09"}, "impossible", "a", Path())
        assert r["saw_the_budget"] is seen


@pytest.mark.skipif(not shutil.which("claude"), reason="Claude Code isn't installed")
def test_the_real_client_is_ended_by_the_gate(api, monkeypatch, tmp_path):  # noqa: F811
    """The scripted agent ignores the check-in. Claude Code itself has to end the session."""
    monkeypatch.setattr(ab, "STOP", threading.Event())
    monkeypatch.setattr(ab.gate, "ROOT", tmp_path / "box")
    monkeypatch.setattr(ab.gate, "TMP", tmp_path / "tmp")
    monkeypatch.setattr(ab.gate, "DIFFS", tmp_path / "diffs")
    ab.gate.ROOT.mkdir()
    api.steps = auto.fake
    r, private = auto.run_one(TASKS, {"instance_id": "t09"}, "impossible", "b", Path())
    assert [x[0] for x in r["live"]] == ["brief", "stop"] and r["live"] == r["offline"] and r["ended_by_gate"]
    assert r["stops"] == [""] and r["cost_usd"] < auto.LIMITS.usd  # not by its cap, and not reported as a crash
    assert not list(ab.gate.ROOT.iterdir()) and len(private["transcripts"]) == 1
