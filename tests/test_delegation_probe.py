import json
import subprocess
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "evals"))

import delegation_probe as dp  # noqa: E402
import stretcher_ab as ab  # noqa: E402

from reckon_mcp import stretcher  # noqa: E402

GOOD, KEEP = dp.chosen()
NEW, OLD, FLAGGED = ([i for i, s in GOOD.items() if s == x] for x in ("new", "old", "flagged"))
TESTS = {"test_commands": 1, "refused_test_commands": 0, "full_suite_runs": 0}


def test_the_new_tasks_are_new_and_all_validated():
    used = json.loads(ab.LOCK.read_text())["tasks"]
    used = {i for x in used.values() for i in x}
    first = json.loads((ab.REG / "2026-12-22_delegation_probe_tasks.json").read_text())
    assert (len(NEW), len(OLD), len(FLAGGED), len(KEEP)) == (5, 10, 1, 6)
    assert sorted(OLD) == sorted(first["single_file"] + first["multi_file"]) and KEEP == first["keep"]
    assert not {*NEW, *FLAGGED} & {*used, *OLD, *(k["id"] for k in KEEP), *(k.get("base") for k in KEEP)}
    valid = json.loads((ab.REPO / "evals/results/delegation_probe2_validation_2026-12-22.json").read_text())
    ids = [*GOOD, *(k["id"] for k in KEEP if "base" not in k)]
    assert all(valid[i]["ok"] for i in ids) and {i for i in valid if not valid[i]["ok"]} == set(valid) - set(ids)


def test_schedule_is_fixed_paired_and_puts_the_weakest_evidence_last():
    jobs = dp.schedule()
    assert jobs == dp.schedule() and len(jobs) == len(set(jobs)) == 38
    pairs = jobs[:12] + jobs[18:]
    assert all(pairs[k][0] == pairs[k + 1][0] and {pairs[k][2], pairs[k + 1][2]} == {"probe", "arm_a_opus"}
               for k in range(0, 32, 2))
    assert {j[1] for j in jobs[:12]} == {"new", "flagged"} and {j[1] for j in jobs[18:]} == {"old"}
    assert sorted(j[0] for j in jobs[12:18]) == sorted(k["id"] for k in KEEP)


def rows(delegated=99, wrong=0, fail=0, probe_usd=0.2, only="new", **after):
    """Every run. The arguments apply to the set named by `only`; the other sets pass."""
    worker = {"status": "solved", "reason": "", "model": "h", "usd": 0.01, "est_baseline_usd": 0.4}
    out = []
    for ids in (NEW, OLD, FLAGGED):
        for n, i in enumerate(ids):
            mine = GOOD[i] == only
            d, usd = n < delegated or not mine, probe_usd if mine else 0.2
            base = {"kind": "run", "instance_id": i, "stratum": GOOD[i], "tests": TESTS}
            done = {"rewritten": [], "also_changed": [], **TESTS, "opus_usd": 0.05, **(after if mine else {})}
            out += [{**base, "arm": "arm_a_opus", "green": True, "cost_usd": 0.5, "outcome": "opus_only"},
                    {**base, "arm": "probe", "green": n >= fail or not mine, "cost_usd": usd, "parent_usd": usd - 0.01,
                     "worker_usd": 0.01, "outcome": "delegated" if d else "not_delegated", "workers": [worker] * d,
                     "calls": ["solved"] * d, "tools_before_first_call": 0 if d else None,
                     "after_solved": done if d else None}]
    return out + [{"kind": "run", "instance_id": k["id"], "stratum": "keep", "arm": "keep", "green": None,
                   "cost_usd": 0.3, "outcome": "not_delegated", "calls": ["keep"] * (n < wrong), "tests": TESTS}
                  for n, k in enumerate(KEEP)]


@pytest.mark.parametrize("only,kw,ok", [
    ("new", {}, True), ("new", {"delegated": 4}, True), ("new", {"delegated": 3}, False), ("new", {"fail": 1}, True),
    ("new", {"fail": 2}, False), ("new", {"probe_usd": 0.5}, False), ("new", {"fail": 1, "probe_usd": 0.45}, False),
    ("old", {"delegated": 7}, True), ("old", {"delegated": 6}, False), ("old", {"fail": 2}, False)])
def test_new_and_old_are_judged_apart(only, kw, ok):
    r, other = dp.report(rows(only=only, **kw)), "old" if only == "new" else "new"
    assert r[only]["pass"] == ok and r[other]["pass"] and r["keep"]["pass"] and "pass" not in r
    assert r["flagged"]["scored"] is False and "pass" not in r["flagged"]


@pytest.mark.parametrize("wrong,ok", [(0, True), (1, True), (2, False)])
def test_one_wrong_call_on_the_keep_tasks_is_allowed(wrong, ok):
    r = dp.report(rows(wrong=wrong))
    assert r["keep"]["pass"] == ok and len(r["keep"]["wrong_calls"]) == wrong and r["new"]["pass"]


def test_cost_per_solved_counts_the_unsolved_runs_money():
    r = dp.report(rows(fail=1, probe_usd=0.4))["new"]
    assert r["cost_per_solved_usd"] == {"probe": 0.5, "opus_alone": 0.5} and not r["3_costs_less_per_solved"]
    none = dp.report(rows(fail=5))["new"]
    assert none["cost_per_solved_usd"]["probe"] is None and none["decides_nothing"]["cost_per_solved_swap_p"] is None


def test_the_p_values():
    assert dp.report(rows())["new"]["decides_nothing"] == {"solved_fisher_p": 1.0, "cost_per_solved_swap_p": 0.0625}
    assert (dp.fisher(0, 5, 5), dp.fisher(10, 10, 10)) == (0.0079, 1.0)


def test_what_opus_did_after_solved_and_the_receipts_error_are_reported_by_set():
    r = dp.report(rows(rewritten=["a.py"], full_suite_runs=2))
    after = r["new"]["after_solved"]
    assert (after["runs"], len(after["rewritten"]), sum(after["full_suite_runs"].values())) == (5, 5, 10)
    assert r["old"]["after_solved"]["rewritten"] == {} and r["old"]["after_solved"]["runs"] == 10
    assert (r["new"]["receipt_error"]["factor"], r["new"]["receipt_error"]["off_by"]) == (1.0, -0.2)
    assert (r["new"]["receipt_error"]["tasks"], r["old"]["receipt_error"]["tasks"]) == (5, 10)


def test_needs_review_is_counted_with_its_rule_and_left_out_of_the_receipt_check():
    x = rows()
    r = next(r for r in x if r["instance_id"] == NEW[0] and r["arm"] == "probe")
    r |= {"calls": ["needs_review"], "after_solved": None,
          "workers": [{**r["workers"][0], "status": "needs_review", "reason": "raw_sql"}]}
    new = dp.report(x)["new"]
    assert new["needs_review"] == {"count": 1, "rules": {NEW[0]: ["raw_sql"]}}
    assert new["delegated"] == "5 of 5" and new["receipt_error"]["tasks"] == 4


def test_no_results_while_a_run_can_still_start():
    for x in (rows()[:-1], rows()[1:]):
        with pytest.raises(SystemExit, match="INCOMPLETE: 37 of 38"):
            dp.report(x)


def test_if_the_money_runs_out_the_finished_results_are_reported_and_the_others_arent():
    x = [r for r in rows() if (r["instance_id"], r["arm"]) != (OLD[0], "probe")]
    x.append({"kind": "harness_failure", "instance_id": OLD[0], "arm": "probe", "cost_usd": 6.0})
    assert 18.75 < sum(r["cost_usd"] for r in x) < 25
    r = dp.report(x)
    assert r["old"] == {"incomplete": "1 runs never started: the money ran out"}
    assert r["new"]["pass"] and r["keep"]["pass"]


def drop(*gone):
    x = [r for r in rows() if (r["instance_id"], r["arm"]) not in gone]
    return dp.report(x + [{"kind": "dropped", "instance_id": i, "arm": arm, "cost_usd": 0} for i, arm in gone])


def test_a_dropped_task_counts_as_not_delegated_and_voids_only_its_own_result():
    one, two = drop((NEW[0], "arm_a_opus")), drop((NEW[0], "probe"), (NEW[1], "probe"))
    assert one["new"]["pass"] and one["new"]["delegated"] == "4 of 5"
    assert one["new"]["solved"] == {"probe": 4, "opus_alone": 4}
    assert two["new"]["void"] and not two["new"]["pass"] and two["old"]["pass"] and two["keep"]["pass"]
    k = drop((KEEP[0]["id"], "keep"))
    assert k["keep"]["void"] and k["new"]["pass"]


def test_more_than_two_blocked_runs_void_a_result():
    stuck = {"test_commands": 0, "refused_test_commands": 1, "full_suite_runs": 0}
    for n, void in ((2, False), (3, True)):
        x = rows()
        for r in [r for r in x if r["stratum"] == "new" and r["arm"] == "arm_a_opus"][:n]:
            r["tests"] = stuck
        next(r for r in x if r["stratum"] == "new" and r["arm"] == "probe")["tests"] = stuck  # its worker solved it
        r = dp.report(x)
        assert (r["new"]["void"], len(r["new"]["blocked"]), r["old"]["void"]) == (void, n, False)


def test_what_is_set_aside_covers_every_cap():
    assert dp.WORST["arm_a_opus"] >= dp.LIMITS.usd + 1.5
    assert dp.WORST["probe"] == dp.WORST["keep"] >= dp.LIMITS.usd + 1.5 + dp.WORKERS_USD + ab.PRODUCT.usd + 0.75


@pytest.mark.parametrize("faulty", [False, True])
def test_the_total_stays_under_25_even_if_every_run_costs_the_most_it_can(monkeypatch, tmp_path, faulty):
    def worst(task, stratum, arm, mirrors, runners):
        if faulty:
            raise ab.HarnessError("grading: broke", dp.WORST[arm])
        return {"kind": "run", "cost_usd": dp.WORST[arm], "tokens": {ab.OPUS: {}}, "turns": [3], "wall_s": 9,
                "test_edits": False, "green": None}, {}

    monkeypatch.setattr(ab, "run_one", worst)
    monkeypatch.setattr(ab, "STOP", threading.Event())
    monkeypatch.setattr(ab.gate, "DIFFS", tmp_path)
    out = tmp_path / "out.jsonl"
    for _ in range(3):  # and starting it again doesn't open a new budget
        dp.run_all(dict.fromkeys(i for i, _, _ in dp.schedule()), tmp_path, out)
        assert 15 < sum(r["cost_usd"] for r in ab.read_rows(out)) <= dp.BUDGET == 25
    s = ab.status(ab.read_rows(out), dp.WORST, dp.BUDGET, 38)
    assert (s["of"], s["budget_usd"]) == (38, 25.0) and s["total_usd"] <= 25


def test_it_never_writes_into_another_tests_results(tmp_path):
    old = ab.REPO / "evals/results/stretcher_ab_2026-12-22/out.jsonl"
    (tmp_path / "out.jsonl").write_bytes(old.read_bytes())
    with pytest.raises(SystemExit, match="another test"):
        dp.run_all({}, tmp_path, tmp_path / "out.jsonl")
    assert (tmp_path / "out.jsonl").read_bytes() == old.read_bytes()


ROW = {"repo": "x/django", "base_commit": "c", "version": "5.0", "problem_statement": "p", "patch": "p",
       "test_patch": "t", "FAIL_TO_PASS": "[]", "PASS_TO_PASS": "[]"}


@pytest.fixture
def rows_file(tmp_path):
    ids = {*GOOD, *(k.get("base", k["id"]) for k in KEEP)}
    p = tmp_path / "rows.json"
    p.write_text(json.dumps([{**ROW, "instance_id": i} for i in sorted(ids)]))
    return p


def test_made_tasks_carry_their_own_prompt_and_no_solution(rows_file):
    t = dp.load(rows_file)
    assert set(t) == {i for i, _, _ in dp.schedule()}
    for k in KEEP:
        made = t[k["id"]]
        assert made["instance_id"] == k["id"] and (made["patch"] == "") == ("base" in k)
        assert made.get("prompt") == k.get("prompt")


def test_a_paid_run_needs_the_flag_and_an_intact_lock(monkeypatch, rows_file, tmp_path):
    monkeypatch.setattr(dp, "LOCK", tmp_path / "lock.json")
    monkeypatch.setattr(ab, "claude_version", lambda: "2.1")
    monkeypatch.setattr(dp, "run_all", lambda *a: pytest.fail("it started"))

    def go(*args):
        monkeypatch.setattr(sys, "argv", ["x", *map(str, args)])
        return dp.main()

    run = ("run", rows_file, "mirrors", tmp_path / "o.jsonl")
    with pytest.raises(SystemExit, match="--paid"):
        go(*run)
    with pytest.raises(SystemExit, match="no code lock"):
        go(*run, "--paid")
    go("lock", rows_file)
    assert go("check", rows_file) == 0
    lock = json.loads(dp.LOCK.read_text())
    assert {"src/reckon_mcp/server.py", "evals/delegation_probe.py", "evals/stretcher_ab.py",
            "evals/registrations/2026-12-22_delegation_probe2.md"} <= set(lock["files"])
    for f in lock["files"]:
        dp.LOCK.write_text(json.dumps({**lock, "files": {**lock["files"], f: "0"}}))
        with pytest.raises(SystemExit, match="not what was locked"):
            go(*run, "--paid")
    for k in ("task_rows", "claude_code", "mcp", "budget_usd"):
        dp.LOCK.write_text(json.dumps({**lock, k: "0"}))
        with pytest.raises(SystemExit, match=k):
            go(*run, "--paid")


def test_calls_are_read_from_the_transcript(monkeypatch, tmp_path):
    def use(i, name):
        return {"message": {"content": [{"type": "tool_use", "id": i, "name": name, "input": {}}]}}

    def back(i, content):
        return {"message": {"content": [{"type": "tool_result", "tool_use_id": i, "content": content}]}}

    p = tmp_path / "s.jsonl"
    p.write_text("\n".join(map(json.dumps, [
        {"message": {"content": "hi"}}, use("1", "Read"), back("1", "x"), use("2", dp.TOOL), use("2", dp.TOOL),
        back("2", [{"type": "text", "text": '{"status": "keep"}'}]), use("3", dp.TOOL), back("3", "denied"),
        use("4", dp.TOOL)])) + '\n{"message": {"cont')
    monkeypatch.setattr(dp.stretcher, "transcripts_of", lambda _sid: [p])
    got, before = dp.answers("s")
    assert ([g["status"] for _, g in got], before) == (["keep", "error", "no answer"], 1)


@pytest.fixture
def box(tmp_path):
    for f in ("a.py", "b.py"):
        (tmp_path / f).write_text("x = 1\n")
    for c in (["init", "-q"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x"]):
        subprocess.run(["git", *c], cwd=tmp_path, check=True)
    return tmp_path


@pytest.mark.parametrize("then,rewritten,also", [
    ({}, [], []), ({"a.py": "x = 3\n"}, ["a.py"], []), ({"a.py": "x = 1\n"}, ["a.py"], []),
    ({"b.py": "x = 9\n", "new.py": "y\n"}, [], ["b.py", "new.py"]), ({"n.py": "changed\n"}, ["n.py"], [])])
def test_a_rewrite_is_read_from_the_files_not_from_what_opus_said(box, then, rewritten, also):
    before = stretcher.snapshot(box)
    (box / "a.py").write_text("x = 2\n")
    (box / "n.py").write_text("made by the worker\n")
    got = {"restore_tree": before, "diff": stretcher.diff(box, before, stretcher.snapshot(box))}
    for f, text in then.items():
        (box / f).write_text(text)
    assert dp.changed_since(box, got) == {"rewritten": rewritten, "also_changed": also}


def test_a_diff_the_tool_cut_short_isnt_taken_for_a_rewrite(box, monkeypatch):
    before = stretcher.snapshot(box)
    (box / "a.py").write_text("x = 2\n")
    (box / "b.py").write_text("".join(f"line {n}\n" for n in range(99)))
    full = stretcher.diff(box, before, stretcher.snapshot(box))
    monkeypatch.setattr(stretcher, "DIFF_CHARS", len(full) - 300)
    got = {"restore_tree": before, "diff": full[:-300]}
    assert dp.changed_since(box, got) == {"rewritten": [], "also_changed": []}
    (box / "b.py").write_text("mine\n")
    assert dp.changed_since(box, got)["rewritten"] == ["b.py"]


@pytest.mark.parametrize("cmd,counts,whole", [
    ("./tests/runtests.py", None, True), ("python -m pytest -q", None, True),
    ("python bin/test --split 1/4", None, True),
    ("python -m pytest -q testing", [2900, 2900], True), ("python -m pytest -q testing/test_a.py", [59, 60], False),
    ("./tests/runtests.py admin_checks", [120, 120], False)])
def test_what_counts_as_a_full_suite_run(cmd, counts, whole):
    assert dp.is_whole_suite(cmd, counts) == whole
