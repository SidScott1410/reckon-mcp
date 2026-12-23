import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "evals"))

import stretcher_ab as ab  # noqa: E402

ORDER = {"single_file": [f"s{i}" for i in range(20)], "multi_file": [f"m{i}" for i in range(19)],
         "hard": [f"h{i}" for i in range(11)], "hard_fallback": [f"f{i}" for i in range(10)]}
OK, BAD = {"ok": True}, {"ok": False}


def settle(bad=()):
    done = {}
    while True:
        chosen, todo = ab.pick(ORDER, done)
        if not todo:
            return chosen, done
        done |= {i: BAD if i in bad else OK for i in todo}


def test_the_first_ten_of_each_list_are_used_when_they_validate():
    chosen, done = settle()
    assert chosen == {k: ORDER[k][:10] for k in ("single_file", "multi_file", "hard")} and len(done) == 30


def test_reserves_come_in_order_and_fallbacks_keep_their_own_label():
    chosen, _ = settle(bad={"s3", "h0", "h1", "h5", "f0"})
    assert chosen["single_file"] == ["s0", "s1", "s2", *[f"s{i}" for i in range(4, 11)]]
    assert chosen["hard"] == ["h2", "h3", "h4", "h6", "h7", "h8", "h9", "h10"]
    assert chosen["large_medium"] == ["f1", "f2"]


def test_schedule_is_fixed_paired_and_puts_the_probe_last():
    chosen, _ = settle()
    jobs = ab.schedule(chosen)
    assert jobs == ab.schedule(chosen) and len(jobs) == 70
    assert all(jobs[k][0] == jobs[k + 1][0] and {jobs[k][2], jobs[k + 1][2]} == set(ab.ARMS) for k in range(0, 60, 2))
    assert [j[0] for j in jobs[60:]] == ["s0", "s1", "s2", "s3", "m0", "m1", "m2", "h0", "h1", "h2"]


def test_the_purse_never_risks_more_than_the_budget():
    p = ab.Purse(50.0)
    assert p.take(6.0)
    threading.Timer(0.2, p.settle, (6.0, 1.0)).start()
    t0 = time.monotonic()
    assert p.take(6.0) and time.monotonic() - t0 > 0.1  # waited for the first to settle: 50 + 6 + 6 > 60
    p.settle(6.0, 5.0)
    assert not p.take(6.0)  # 56 spent and nothing running: stop


def rows(b_fail=(), b_cost=0.03, escalated=()):
    out = []
    for i in range(30):
        iid, s = f"t{i}", ["single_file", "multi_file", "hard"][i // 10]
        base = {"kind": "run", "instance_id": iid, "stratum": s, "wall_s": 10}
        out.append({**base, "arm": "arm_a_opus", "green": True, "cost_usd": 0.7, "tier": "opus",
                    "outcome": "opus_only", "tokens": {"claude-opus-5-6": {"output_tokens": 100}}})
        esc = {"outcome": "escalated", "escalation": "check_failed"} if i in escalated else {"outcome": "kept_on_haiku"}
        out.append({**base, "arm": "arm_b_stretcher", "green": i not in b_fail, "tier": "haiku",
                    "cost_usd": b_cost + (0.7 if i in escalated else 0), "est_baseline_usd": 0.8,
                    "est_uncorrected_usd": 1.0, "over_product_caps": i == 0, "tokens": {}, **esc})
    return out


def test_report_applies_both_thresholds():
    r = ab.report(rows(b_fail={3}))
    assert r["success"] and r["shortfall"] == 1 and r["only_opus_arm"] == ["t3"] and r["mcnemar_p"] == 1.0
    assert not ab.report(rows(b_fail={3, 4}))["threshold_1_pass_rate"]
    few, many = ab.report(rows(escalated=set(range(7)))), ab.report(rows(escalated=set(range(9))))
    assert few["threshold_2_savings"] and not many["threshold_2_savings"] and not many["success"]
    e = r["estimate_check"]
    assert e["off_by"] == pytest.approx(0.8 / 0.7 - 1, abs=1e-4) and not e["receipt_must_change"]
    assert e["uncorrected_off_by"] == pytest.approx(1 / 0.7 - 1, abs=1e-4)
    assert e["now"]["off_by"] == e["uncorrected_off_by"] and e["now"]["receipt_must_change"]  # $1.00 against $0.70
    assert r["kept_but_over_product_caps"] == ["t0"]


def test_no_results_before_every_run_is_in():
    with pytest.raises(SystemExit, match="INCOMPLETE: 59 of 60 .*no peeking"):
        ab.report(rows()[:-1])


def test_dropped_tasks_leave_both_arms_and_more_than_three_void_the_test():
    def drop(n):
        return [r for r in rows() if not (r["arm"] == "arm_b_stretcher" and int(r["instance_id"][1:]) < n)] + [
            {"kind": "dropped", "instance_id": f"t{i}", "arm": "arm_b_stretcher", "cost_usd": 0} for i in range(n)]
    three, four = ab.report(drop(3)), ab.report(drop(4))
    assert three["tasks"] == 27 and three["success"] and three["solved"]["arm_a_opus"] == 27
    assert four["void"] and not four["success"]


def test_exact_mcnemar():
    assert ab.mcnemar(0, 0) == 1.0 and ab.mcnemar(5, 0) == pytest.approx(0.0625)
    assert ab.mcnemar(1, 6) == pytest.approx(0.125)


def test_a_paid_run_needs_the_flag(monkeypatch, tmp_path):
    (tmp_path / "t.json").write_text("[]")
    monkeypatch.setattr(sys, "argv", ["x", "run", str(tmp_path / "t.json"), "m", "o"])
    with pytest.raises(SystemExit, match="--paid"):
        ab.main()


TASK = {"instance_id": "t1", "repo": "x/sphinx", "problem_statement": "p", "patch": "", "version": "1.0",
        "test_patch": "diff --git a/test_a.py b/test_a.py\n", "FAIL_TO_PASS": '["test_a.py::test_x"]',
        "PASS_TO_PASS": "[]"}


def test_the_lock_covers_every_module_and_the_task_rows(monkeypatch, tmp_path):
    assert {"src/reckon_mcp/hooks.py", "src/reckon_mcp/stretcher.py", "evals/swe_gate.py"} <= set(ab.LOCKED)
    tasks = {i: {**TASK, "instance_id": i} for x in ORDER.values() for i in x}
    (tmp_path / "ids.json").write_text(ab.json.dumps(ORDER))
    (tmp_path / "valid.json").write_text(ab.json.dumps(settle()[1]))
    monkeypatch.setattr(ab, "IDS", tmp_path / "ids.json")
    monkeypatch.setattr(ab, "LOCK", tmp_path / "lock.json")
    monkeypatch.setattr(ab, "claude_version", lambda: "2.1")
    ab.LOCK.write_text(ab.json.dumps(ab.make_lock(tmp_path / "valid.json", tasks)))
    assert ab.check_lock(tasks)["haiku_context_limit"] == 85_000
    tasks["s0"] = {**tasks["s0"], "problem_statement": "edited"}
    with pytest.raises(SystemExit, match="the task rows"):
        ab.check_lock(tasks)


def fake_env(box):
    exe = box / ".venv/bin/python"
    exe.parent.mkdir(parents=True)
    exe.write_text(f'#!/bin/sh\nexec {sys.executable} "$@"\n')  # not a link: that would lose this venv's packages
    exe.chmod(0o755)


def test_a_hanging_test_run_counts_as_failed_and_is_killed(monkeypatch, tmp_path):
    fake_env(tmp_path)
    (tmp_path / "test_a.py").write_text("import time\n\n\ndef test_x():\n    time.sleep(60)\n")
    monkeypatch.setattr(ab.gate, "TEST_TIMEOUT_S", 2)
    monkeypatch.setattr(ab.gate, "TMP", tmp_path / "tmp")
    t0 = time.monotonic()
    assert ab.gate.statuses(TASK, tmp_path) == {"test_a.py::test_x": False} and 2 <= time.monotonic() - t0 < 10
    assert ab.named_check(TASK, tmp_path)[0] is False


@pytest.fixture
def play(monkeypatch, tmp_path):
    """Runs the two tasks s1 and s2 through run_all with a stand-in for run_one. Returns the rows on disk."""
    monkeypatch.setattr(ab, "WORKERS", 1)
    monkeypatch.setattr(ab, "STOP", threading.Event())
    monkeypatch.setattr(ab.gate, "DIFFS", tmp_path)
    monkeypatch.setattr(ab.gate, "ROOT", tmp_path / "box")
    out = tmp_path / "out.jsonl"

    def go(run_one, paused=None, **kw):
        monkeypatch.setattr(ab, "run_one", run_one)
        chosen = {"single_file": ["s1", "s2"], "multi_file": [], "hard": []}
        if paused:
            with pytest.raises(SystemExit, match=paused):
                ab.run_all(dict.fromkeys(["s1", "s2"], TASK), tmp_path, out, chosen, **kw)
        else:
            ab.run_all(dict.fromkeys(["s1", "s2"], TASK), tmp_path, out, chosen, **kw)
        return ab.read_rows(out)

    go.out = out
    return go


def fine(task, stratum, arm, mirrors):
    return {"kind": "run", "cost_usd": 0.5, "green": True, "tokens": {"claude-opus-5-6": {}}, "turns": [3],
            "wall_s": 9, "test_edits": False}, {}


def spend(arm, iid):
    """A transcript in the place Claude Code would write it for that sandbox."""
    from reckon_mcp.synthetic import clean_feature

    name = ab.re.sub(r"[^A-Za-z0-9]", "-", ab.os.path.realpath(ab.box_of(arm, iid)))
    s = clean_feature()
    path = ab.default_transcript_dir() / name / "x.jsonl"
    s.write(path)
    now = time.time()
    ab.os.utime(path, (now, now))  # Linux can stamp a new file a few ms early, before the run it belongs to
    return sum(t.cost_usd for t in ab.parse_transcript(ab.default_transcript_dir() / name / "x.jsonl").turns)


def kinds(rows, but=("started",)):
    return [r["kind"] for r in rows if r["kind"] not in but]


def test_an_account_limit_pauses_the_runner_and_drops_nothing(play):
    def limit(*a):
        raise ab.HarnessError("You've hit your session limit · resets 3pm", 0.1, from_claude=True)

    assert kinds(play(limit, paused="PAUSED: an account limit")) == ["paused"]
    assert kinds(play(fine)) == ["paused"] + ["run"] * 6


def test_other_faults_are_retried_once_then_dropped(play):
    def fault(*a):
        raise ab.HarnessError("grading: authentication module broke", 0.1)

    assert kinds(play(fault)) == ["harness_failure", "harness_failure", "dropped"] * 6


def test_money_spent_before_an_unexpected_error_is_counted(play):
    def broken(task, stratum, arm, mirrors):
        broken.cost = spend(arm, "s1" if not broken.cost else "s2")
        raise ValueError("something else")

    broken.cost = 0.0
    rows = play(broken, stop_after=1)
    first = next(r for r in rows if r["kind"] == "harness_failure")
    paid = [r["cost_usd"] for r in rows if r["kind"] == "harness_failure"]
    assert broken.cost > 0 and first["cost_usd"] in (0.0, pytest.approx(broken.cost, abs=1e-5)) and sum(paid) > 0


def test_a_crash_is_priced_and_run_again(play, capsys):
    iid, stratum, arm = ab.schedule({"single_file": ["s1", "s2"], "multi_file": [], "hard": []})[0]
    start = {"kind": "started", "run": "r0", "instance_id": iid, "stratum": stratum, "arm": arm, "cost_usd": 0.0}
    play.out.write_text(ab.json.dumps({**start, "at": time.time() - 5}) + '\n{"kind": "run", "run": "r0", "inst')
    lost = spend(arm, iid)
    rows = play(fine)
    assert "skipped a line that was cut short" in capsys.readouterr().out
    assert kinds(rows) == ["interrupted"] + ["run"] * 6
    assert lost > 0 and sum(r["cost_usd"] for r in rows) == pytest.approx(lost + 3.0, abs=1e-5)
    assert kinds(play(fine)) == kinds(rows)  # nothing left to do, and the crash isn't charged twice


def test_a_stop_by_hand_keeps_finished_runs_and_starts_nothing_more(play):
    def stopped(*a):
        if stopped.n:
            ab.STOP.set()
            raise ab.Interrupted
        stopped.n += 1
        return fine(*a)

    stopped.n = 0
    assert kinds(play(stopped, paused="stopped by hand")) == ["run", "interrupted"]


def test_a_change_after_the_lock_pauses_before_the_next_start(play):
    def guard():
        guard.n += 1
        if guard.n > 2:
            raise SystemExit("not what was locked: Claude Code is 9.9")

    guard.n = 0
    assert kinds(play(fine, paused="Claude Code is 9.9", guard=guard)) == ["run", "run"]


def test_stop_after_pauses_cleanly_and_status_shows_faults_but_no_results(play):
    rows = play(fine, stop_after=2)
    s = ab.status(rows)
    assert kinds(rows) == ["run", "run"] and (s["runs_done"], s["of"], s["total_usd"]) == (2, 70, 1.0)
    assert not s["look_at"] and not s["every_run_so_far_failed"] and s["going_or_cut_off"] == 0
    assert not any(w in ab.json.dumps(s) for w in ("arm_", "green", "solved", "haiku", "opus"))
    bad = {**rows[1], "cost_usd": 0.0, "tokens": {"claude-x": {}}, "green": False}
    assert "cost nothing, another model answered" in ab.status([bad])["look_at"][0]
    assert ab.status([bad])["every_run_so_far_failed"]


def test_two_runners_cannot_share_a_file(play):
    def second(*a):
        with pytest.raises(SystemExit, match="another runner"):
            ab.run_all({}, None, play.out, {"single_file": [], "multi_file": [], "hard": []})
        return fine(*a)

    play(second, stop_after=1)


def test_what_is_set_aside_covers_every_cap():
    cap = {k: v.usd for k, v in ab.LIMITS.items()}
    assert ab.WORST["arm_a_opus"] >= cap["opus"] + 1.5
    assert ab.WORST["arm_b_stretcher"] >= max(cap["haiku"], cap["sonnet"]) + cap["opus"] + 2.25
    assert ab.WORST["probe"] >= cap["opus"] + ab.PROBE_WORKERS_USD + ab.PRODUCT.usd + 2.25


def test_forced_colour_is_read_and_temp_folders_are_apart_from_the_repo(monkeypatch, tmp_path):
    fake_env(tmp_path)
    (tmp_path / "pytest.ini").write_text("[pytest]\naddopts = --color=yes\n")
    (tmp_path / "test_a.py").write_text("def test_x(tmp_path):\n    assert 'grade' in str(tmp_path)\n")
    assert ab.gate.TMP.parts[1] not in ("tmp", "private")
    monkeypatch.setattr(ab.gate, "TMP", tmp_path / "tmp")
    assert ab.gate.statuses(TASK, tmp_path) == {"test_a.py::test_x": True}
    a, b = ab.box_env(tmp_path / "a")["TMPDIR"], ab.box_env(tmp_path / "b")["TMPDIR"]
    assert a != b and a.startswith(str(tmp_path / "tmp"))


@pytest.mark.parametrize("faulty", [False, True])
def test_the_total_stays_under_60_even_if_every_run_costs_the_most_it_can(monkeypatch, tmp_path, faulty):
    def worst(task, stratum, arm, mirrors):
        time.sleep(0.002)
        if faulty:
            raise ab.HarnessError("grading: broke", ab.WORST[arm])
        return {**fine(task, stratum, arm, mirrors)[0], "cost_usd": ab.WORST[arm]}, {}

    monkeypatch.setattr(ab, "run_one", worst)
    monkeypatch.setattr(ab, "STOP", threading.Event())
    monkeypatch.setattr(ab.gate, "DIFFS", tmp_path)
    chosen, _ = settle()
    tasks = dict.fromkeys([i for x in chosen.values() for i in x], TASK)
    for _ in range(3):  # and starting it again doesn't open a new budget
        ab.run_all(tasks, tmp_path, tmp_path / "out.jsonl", chosen)
        total = sum(r["cost_usd"] for r in ab.read_rows(tmp_path / "out.jsonl"))
        assert 45 < total <= ab.BUDGET == 60


def test_the_receipt_factor_is_within_25_percent_on_both_measured_sets():
    r = ab.report(ab.read_rows(ab.REPO / "evals/results/stretcher_ab_2026-12-22/out.jsonl"))
    e = r["estimate_check"]
    assert r["success"] and (e["off_by"], e["receipt_must_change"]) == (-0.3832, True)  # as registered, for good
    assert e["now"]["calibration"] == ab.stretcher.CALIBRATION and not e["now"]["receipt_must_change"]
    assert e["now"]["off_by"] < 0  # too low here, so the receipt doesn't overstate what was saved
    assert abs(34.76 * ab.stretcher.CALIBRATION / 27.99 - 1) <= 0.25  # the 40 gate tasks, amendment 1
