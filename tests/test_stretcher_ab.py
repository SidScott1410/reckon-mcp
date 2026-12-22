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
                    "cost_usd": b_cost + (0.7 if i in escalated else 0), "est_baseline_usd": 0.8, "tokens": {}, **esc})
    return out


def test_report_applies_both_thresholds():
    r = ab.report(rows(b_fail={3}))
    assert r["success"] and r["shortfall"] == 1 and r["only_opus_arm"] == ["t3"] and r["mcnemar_p"] == 1.0
    assert not ab.report(rows(b_fail={3, 4}))["threshold_1_pass_rate"]
    few, many = ab.report(rows(escalated=set(range(7)))), ab.report(rows(escalated=set(range(9))))
    assert few["threshold_2_savings"] and not many["threshold_2_savings"] and not many["success"]
    assert r["estimate_check"]["off_by"] == pytest.approx(0.8 / 0.7 - 1, abs=1e-4)


def test_no_results_before_every_run_is_in():
    with pytest.raises(SystemExit, match="no peeking"):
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
