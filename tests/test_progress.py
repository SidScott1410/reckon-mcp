"""Progress without tests, and the budget gate: progress.py, its hook and its place in the ledger."""
import json
import sys
import time
from pathlib import Path

import pytest
from test_hooks import run

from reckon_mcp import hooks, progress, server
from reckon_mcp.ledger import ToolCall, audit_file, parse_records, parse_transcript
from reckon_mcp.synthetic import TURN_COST_USD, bash_retry_loop

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "evals"))

import budget_autonomy_eval as scripted  # noqa: E402

ROOT = "/w"


def edit(old, new, path="a.py", **meta):
    return "Edit", {"file_path": f"{ROOT}/{path}", "old_string": old, "new_string": new}, meta


def sh(cmd, out=""):
    return "Bash", {"command": cmd}, {"out": out}


def read(path, **k):
    return "Read", {"file_path": f"{ROOT}/{path}", **k}, {}


def feed(p, *steps):
    for name, inp, meta in steps:
        c = ToolCall(index=feed.n, id=str(feed.n), name=name, input=inp, has_result=True, cost_usd=0.1,
                     output=str(meta.get("out", "")), is_error=bool(meta.get("bad")),
                     result_meta={k: v for k, v in meta.items() if k not in ("out", "bad")})
        c.label = "clean_edit" if name == "Edit" else "ok"
        if name == "Bash":
            c.diagnostics = progress.diagnostics(inp["command"], meta["out"])
        feed.n += 1
        p.observe(c)
    return p.close()


feed.n = 0


def test_new_lines_count_once_and_only_while_they_survive():
    p = progress.Progress(ROOT)
    t = feed(p, edit("a = 1", "a = 1\nb = 2\n\n# why\nc = 3"))
    assert (t.new_lines, t.score, t.rollbacks) == (2, 2, 0) and t.verified_share == 1
    t = feed(p, edit("b = 2", "b = 4"), edit("b = 4", "b = 2"))
    assert (t.new_lines, t.rollbacks) == (0, 1) and t.flat


def test_going_back_and_forth_scores_only_the_first_time():
    p = progress.Progress(ROOT)
    there, back = edit("x = f()", "x = g()"), edit("x = g()", "x = f()")
    assert feed(p, there).new_lines == 2  # one line out, one in
    for _ in range(3):
        t = feed(p, back, there, back, there)
        assert t.new_lines == 0 and t.rollbacks == 4 and t.flat


def test_rewriting_its_own_lines_differently_each_time_is_not_progress():
    p = progress.Progress(ROOT)
    assert feed(p, edit("x = 0", "x = 1")).new_lines == 2
    t = feed(p, edit("x = 1", "x = 2"), edit("x = 2", "x = 3"), edit("x = 3", "x = 4"))
    assert (t.new_lines, t.reworked_lines, t.score) == (0, 1, 0) and t.flat


def test_deleting_dead_code_is_progress_and_formatting_is_not():
    assert feed(progress.Progress(ROOT), edit("def old():\n    return 1", "")).new_lines == 2
    assert feed(progress.Progress(ROOT), edit("if x:\n  y( )", "if x:\n      y( )")).score == 0


@pytest.mark.parametrize("path,text,n", [("a.py", "# note\nx = 1", 1), ("a.py", '"""Long\nstory."""\nx = 1', 1),
                                         ("a.ts", "// note\nx()", 1), ("a.md", "# Title\ntext", 2),
                                         ("a.sql", "-- note\nselect 1", 1)])
def test_comments_dont_count_but_headings_do(path, text, n):
    assert len(progress.meaningful(path, text)) == n


def test_claude_codes_own_patch_is_used_when_there_is_one():
    patch = [{"lines": [" def f():", "-    return a - b", "+    return a + b"]}]
    p = progress.Progress(ROOT)
    assert feed(p, edit("-", "+", structuredPatch=patch)).new_lines == 2
    back = [{"lines": ["-    return a + b", "+    return a - b"]}]
    assert feed(p, edit("+", "-", structuredPatch=back)).rollbacks == 1


@pytest.mark.parametrize("cmd", ["git checkout -- a.py", "git restore a.py", "git checkout .", "git reset --hard",
                                 "git stash"])
def test_git_can_take_the_work_away(cmd):
    t = feed(progress.Progress(ROOT), edit("x = 0", "x = 1\ny = 2"), sh(cmd))
    assert t.new_lines == 0 and t.rollbacks == 1 and t.score < 0


def test_switching_branch_or_restoring_another_file_takes_nothing():
    t = feed(progress.Progress(ROOT), edit("x = 0", "x = 1"), sh("git checkout main"), sh("git restore b.py"))
    assert t.new_lines == 2 and t.rollbacks == 0


@pytest.mark.parametrize("cmd,out,n", [
    ("ruff check src", "Found 12 errors.\n[*] 3 fixable", 12), ("ruff check .", "All checks passed!", 0),
    ("mypy pkg", "Found 4 errors in 2 files (checked 9 source files)", 4),
    ("mypy pkg", "Success: no issues found in 9 source files", 0),
    ("npx tsc --noEmit", "a.ts(1,2): error TS2304: x\nb.ts(1,2): error TS2304: y", 2),
    ("npx eslint .", "✖ 7 problems (7 errors, 0 warnings)", 7), ("pyright", "3 errors, 0 warnings", 3),
    ("ls", "Found 3 errors", None), ("ruff format .", "3 files reformatted", None), ("mypy pkg", "crash", None)])
def test_diagnostic_counts(cmd, out, n):
    assert progress.diagnostics(cmd, out) == n


def test_only_a_new_low_in_findings_counts():
    p = progress.Progress(ROOT)
    c = "ruff check src"
    assert feed(p, sh(c, "Found 9 errors."), edit("a", "b"), sh(c, "Found 5 errors.")).diagnostics_fixed == 4
    t = feed(p, edit("c", "d"), sh(c, "Found 8 errors."), edit("e", "f"), sh(c, "Found 5 errors."))
    assert t.diagnostics_fixed == 0


def test_looking_is_fine_once_then_it_has_to_lead_somewhere():
    p = progress.Progress(ROOT)
    first = feed(p, *(read(f"f{k}.py") for k in range(5)))
    assert first.score == 5 and not first.flat
    assert feed(p, *(read(f"g{k}.py") for k in range(5))).flat
    feed(p, edit("a", "b"))
    assert not feed(p, read("h.py")).flat  # after some work, one tranche of looking again


def test_repeats_count_against_unless_something_changed():
    p = progress.Progress(ROOT)
    t = feed(p, read("a.py"), read("a.py"), read("a.py", offset=5, limit=2), sh("python -m app"), sh("python -m app"))
    assert (t.explored, t.rereads, t.repeated_checks) == (3, 1, 1)
    t = feed(p, edit("x", "y"), read("a.py"), sh("python -m app"))
    assert (t.rereads, t.repeated_checks) == (0, 0)


def test_shell_commands_that_write_files_count_once_each():
    p = progress.Progress(ROOT)
    t = feed(p, sh("sed -i 's/a/b/' x.py"), sh("sed -i 's/a/b/' x.py"), sh("echo hi > notes.txt"), sh("ls 2>/dev/null"),
             sh("python x.py > /tmp/out.txt"), sh("grep '=>' a.js 2>&1"))
    assert t.shell_writes == 2


def test_scratch_files_and_failed_edits_count_for_nothing():
    p = progress.Progress(ROOT)
    p.observe(ToolCall(index=0, id="a", name="Write", input={"file_path": "/tmp/s.py", "content": "x\ny"}))
    p.observe(ToolCall(index=1, id="b", name="Edit", is_error=True, input=edit("a", "b")[1]))
    assert p.close().built == 0


def make(path, text, run=True):
    steps = [("Write", {"file_path": f"{ROOT}/{path}", "content": text}, {"type": "create"})]
    return [*steps, sh(f"python {path}")] if run else steps


def tried(p):
    """A session that has made and run its first script, which counts."""
    assert feed(p, *make("first.py", "a = 1\nb = 2")).new_lines == 2
    return p


def test_scripts_made_only_to_try_something_dont_count_after_the_first():
    t = feed(tried(progress.Progress(ROOT)), *make("x/t1.py", "c = 1\nd = 2"), *make("x/t2.py", "e = 1"))
    assert (t.built, t.tryouts) == (0, 2)


@pytest.mark.parametrize("asked", ["Put it in x/t1.py", "Fill the x/ folder", "Please write three small scripts"])
def test_files_the_user_asked_for_count(asked):
    assert feed(tried(progress.Progress(ROOT, asked)), *make("x/t1.py", "c = 1\nd = 2")).new_lines == 2


@pytest.mark.parametrize("use", [edit("pass", "from x.t1 import c", "app.py"),
                                 edit("a", "run: python x/t1.py", "Makefile"),
                                 sh("git add -A"), sh("git add x"), sh("git add x/t1.py && git commit -m 'more'")])
def test_files_the_project_uses_or_git_holds_count_even_if_that_comes_later(use):
    p = tried(progress.Progress(ROOT))
    assert feed(p, *make("x/t1.py", "c = 1\nd = 2")).built == 0
    assert feed(p, use, read("z.py")).new_lines >= 2


def test_a_script_that_only_other_tryouts_use_is_one_too():
    p = tried(progress.Progress(ROOT))
    t = feed(p, *make("x/common.py", "c = 1", run=False), *make("x/t1.py", "from common import c\nprint(c)"),
             read("a.py"), read("b.py"))
    assert (t.built, t.tryouts) == (0, 2)


def test_a_script_not_run_yet_waits_for_the_next_checkpoint():
    p = tried(progress.Progress(ROOT))
    assert feed(p, read("a.py"), *make("x/t1.py", "c = 1\nd = 2", run=False)).built == 0
    assert feed(p, read("b.py"), read("c.py"), read("d.py")).new_lines == 2  # never run, so it isn't a tryout
    assert feed(p, read("e.py"), *make("notes.md", "# Notes\nmore", run=False)).new_lines == 2


def test_real_work_after_a_file_turns_out_to_be_a_tryout_still_counts():
    p = tried(progress.Progress(ROOT))
    big = "\n".join(f"v{k} = {k}" for k in range(50))
    assert feed(p, *make("x/big.py", big, run=False), read("a.py"), read("b.py")).new_lines == 50
    assert feed(p, sh("python x/big.py"), edit("q = 0", "q = 1\nr = 2")).new_lines == 3


def test_a_script_written_with_a_here_document_is_no_different():
    p = tried(progress.Progress(ROOT))
    here = [sh(f"cat > x/t{k}.py <<'E'\nprint(a > {k})\nE\npython x/t{k}.py") for k in range(3)]
    t = feed(p, *here)
    assert (t.shell_writes, t.tryouts) == (0, 3)


def test_a_greater_than_sign_in_quotes_or_a_here_document_writes_nothing():
    t = feed(progress.Progress(ROOT), sh('python fit.py "a>b" \'c > d\''), sh("python - <<'E'\nprint(a > b)\nE"),
             sh('python fit.py > "out.csv"'))
    assert t.shell_writes == 1


def fails(cmd, out):
    return "Bash", {"command": cmd}, {"out": out, "bad": True}


def test_a_check_that_fails_as_before_after_a_change_counts_against():
    p = progress.Progress(ROOT)
    c = "python tools/accept.py"
    t = feed(p, fails(c, "NO: took 0.51 seconds"), edit("a", "b"), fails(c, "NO: took 0.53 seconds"))
    assert t.same_failures == 1
    t = feed(p, fails(c, "NO: took 0.52 seconds"), edit("c", "d"), fails(c, "NO: 3 rows are wrong"))
    assert t.same_failures == 0  # nothing had changed the first time, and the second is a new message
    assert feed(p, edit("e", "f"), sh(c, "ok"), edit("g", "h"), fails(c, "NO: 3 rows are wrong")).same_failures == 0


@pytest.mark.parametrize("cmd", ["git checkout " + "a" * 60 + "!", "git restore " + "a/b " * 2000 + "!",
                                 "python " + "a " * 3000 + "!", "cat <<E\n" * 500, "echo " + "'a" * 3000])
def test_no_command_can_stall_the_hook(cmd):
    t0 = time.monotonic()
    feed(progress.Progress(ROOT), sh(cmd))
    assert time.monotonic() - t0 < 1


def test_one_script_that_nothing_uses_counts_if_it_works():
    p = progress.Progress(ROOT)
    t = feed(p, read("data.csv"), *make("scripts/foo.py", "a = 1\nb = 2"), read("notes.md"))
    assert (t.new_lines, t.tryouts, t.churn_usd) == (2, 0, 0)
    assert feed(p, edit("b = 2", "b = 3\nc = 4", "scripts/foo.py"), sh("python scripts/foo.py")).tryouts == 0


@pytest.mark.parametrize("later,tryouts", [
    ([], 0), ([sh("python s.py")], 0), ([("Bash", {"command": "python s.py"}, {"out": "Error 2", "bad": True})], 1)])
def test_one_script_that_never_works_is_a_tryout(later, tryouts):
    write, run_it = make("s.py", "a = 1")
    t = feed(progress.Progress(ROOT), write, (*run_it[:2], {"out": "Error", "bad": True}), *later)
    assert t.tryouts == tryouts


def test_work_in_another_folder_than_the_sessions_own_counts():
    for path, n in (("/other/repo/a.py", 2), ("/tmp/x/a.py", 0), ("/private/tmp/a.py", 0), ("/var/folders/z/a.py", 0)):
        p = progress.Progress(ROOT)
        feed(p, ("Write", {"file_path": path, "content": "a = 1\nb = 2"}, {"type": "create"}))
        assert sum(p.size.values()) == n


def test_a_stash_that_is_popped_again_takes_nothing_away():
    p = progress.Progress(ROOT)
    t = feed(p, edit("x = 0", "x = 1\ny = 2"), sh("git stash; python -m app; git stash pop"))
    assert (t.new_lines, t.rollbacks) == (3, 0)
    t = feed(p, edit("z = 0", "z = 1"), sh("git stash"), sh("python -m app"), sh("git stash pop"))
    assert (t.new_lines, t.rollbacks) == (2, 0)


def test_tidying_its_own_code_isnt_churn_unless_a_check_keeps_failing():
    p = progress.Progress(ROOT)
    feed(p, edit("x = 0", "x = 1\ny = 2\nz = 3"))
    t = feed(p, edit("y = 2\nz = 3", "yz = 5"))
    assert t.score == 0 and t.churn_usd == 0
    bad = ("Bash", {"command": "python check.py"}, {"out": "no", "bad": True})
    t = feed(p, bad, edit("yz = 5", "yz = 6"), bad)
    assert t.same_failures == 1 and t.churn_usd == pytest.approx(0.2)


def test_a_script_that_only_mentions_git_restore_is_judged_by_what_it_writes():
    p = progress.Progress(ROOT)
    feed(p, edit("a", "b"))
    t = feed(p, sh("python - <<'E'\nopen('x.py', 'w').write('git checkout -- a.py')\nE"),
             sh("git commit -m 'undo git stash'"))
    assert (t.rollbacks, t.shell_writes, t.commits) == (0, 1, 1)


# ---- the gate -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("env,want", [({}, None), ({"BUDGET": "4"}, (1.0, 4.0)), ({"TRANCHE": "0.5"}, (0.5, None)),
                                      ({"BUDGET": "4", "TRANCHE": "2"}, (2.0, 4.0)), ({"BUDGET": "0"}, None),
                                      ({"BUDGET": "-1"}, None), ({"BUDGET": "nan"}, None), ({"BUDGET": "inf"}, None),
                                      ({"BUDGET": "ten"}, None)])
def test_off_unless_a_sensible_limit_is_set(monkeypatch, env, want):
    names = {"BUDGET": "RECKON_AUTONOMY_BUDGET_USD", "TRANCHE": "RECKON_TRANCHE_USD"}
    for k, n in names.items():
        monkeypatch.delenv(n, raising=False)
        if k in env:
            monkeypatch.setenv(n, env[k])
    assert progress.limits() == want


def test_the_scripted_sessions():
    rows, failures = scripted.run()
    assert len(rows) == 14 and not failures


def play(s, tmp_path, monkeypatch, budget=None, tranche=None):
    for k, v in (("RECKON_AUTONOMY_BUDGET_USD", budget), ("RECKON_TRANCHE_USD", tranche)):
        if v:
            monkeypatch.setenv(k, str(v))
    out = []
    for p in s.replay(tmp_path / "projects/p" / f"{s.session_id}.jsonl"):
        out.append(hooks.hook_output(p, hooks.record_tool_use(p)))
    return out


def test_a_stop_is_said_on_every_call_and_reaches_the_model_after_a_failed_one(tmp_path, monkeypatch):
    out = play(scripted.oscillating_refactor(), tmp_path, monkeypatch, budget=4)
    said = {k: x for k, x in enumerate(out) if x}
    assert min(said) == 14 and said[14]["decision"] == "block" and "Nobody is watching" in said[14]["reason"]
    assert sorted(k for k, x in said.items() if x.get("continue") is False) == list(range(28, 42))
    failed = next(x for k, x in said.items() if k > 28 and "hookSpecificOutput" in x)
    assert "Make no more tool calls" in failed["hookSpecificOutput"]["additionalContext"]


def test_the_budget_ends_even_a_productive_session_but_lets_it_wrap_up(tmp_path, monkeypatch):
    out = play(scripted.type_annotation(), tmp_path, monkeypatch, budget=1)
    said = {k: x for k, x in enumerate(out) if x and k != 13}  # 13 is the loop breaker's, on unverified spend
    assert min(said) == 14 and "budget check-in: $1.05 of a $1.00 budget" in json.dumps(said[14])
    assert min(k for k, x in said.items() if x.get("continue") is False) == 14 + progress.LAST_CALLS


def flat_pairs(tmp_path, *steps, tranche=1.0):
    s = scripted.Script("flatpairs01", "Look into it.")
    for step in steps:
        step(s)
    tr = parse_transcript(s.s.write(tmp_path / "s.jsonl"))
    return [c["action"] for c in progress.simulate(tr, tranche).checkpoints]


def test_looking_at_new_things_never_ends_a_session(tmp_path):
    did = flat_pairs(tmp_path, *(lambda s, k=k: s.read(f"f{k}.py") for k in range(90)))
    assert did == [None, "brief", "warn", "warn", "warn", "warn"]


def test_a_commit_or_a_surviving_edit_in_either_stretch_keeps_it_going(tmp_path):
    def same(s):
        s.sh("python -m app", "no")

    def commit(s):
        s.sh("git commit -m 'wip'", "1 file changed")

    assert flat_pairs(tmp_path, *[same] * 30) == ["brief", "stop"]
    assert flat_pairs(tmp_path, commit, *[same] * 29) == ["brief", "warn"]


def test_a_new_message_from_the_user_starts_the_gate_again(tmp_path, monkeypatch):
    s = scripted.oscillating_refactor()
    s.user("Keep the function. Go on.")
    for k in range(20):
        s.call("Edit", {"file_path": f"/work/demo/n{k}.py", "old_string": "a", "new_string": f"b{k}\nc{k}"}, "ok")
    out = play(s, tmp_path, monkeypatch, budget=4)
    assert out[41]["continue"] is False and not any(out[42:])


def test_tests_switch_the_score_off_but_not_the_budget(tmp_path, monkeypatch):
    s = scripted.Script("withtests01", "Fix it.")
    s.sh("pytest -q", "1 failed, 3 passed in 0.1s", True)
    for k in range(40):
        s.read("a.py").read(f"b{k}.py")
    out = play(s.s, tmp_path, monkeypatch, budget=4)
    assert min(k for k, x in enumerate(out) if x) == 57 and "budget check-in" in json.dumps(out[57])
    assert audit_file(tmp_path / "projects/p" / f"{s.s.session_id}.jsonl").testless_progress is None


def test_two_dear_replies_are_not_enough_to_judge(tmp_path):
    s = scripted.Script("dearreplies", "Look.").read("a.py", "a.py", "a.py", "a.py", "a.py").s
    g = progress.simulate(parse_transcript(s.write(tmp_path / "s.jsonl")), TURN_COST_USD / 2)
    assert g.checkpoints[0]["call"] == progress.MIN_CALLS - 1


def test_the_result_can_come_from_the_payload(tmp_path, monkeypatch):
    """In a live session the transcript doesn't have the last call's result yet when its hook runs."""
    monkeypatch.setenv("RECKON_AUTONOMY_BUDGET_USD", "4")
    s = scripted.oscillating_refactor()
    s.cuts = [k - 1 for k in s.cuts]
    path = tmp_path / "s.jsonl"
    did = [hooks.record_tool_use(p)["checkpoint"] for p in s.replay(path)]
    assert did.index("brief") == 14 and did.index("stop") == 28


def test_the_loop_breaker_and_the_gate_can_speak_together(tmp_path, monkeypatch):
    out = play(bash_retry_loop(), tmp_path, monkeypatch, tranche=6 * TURN_COST_USD - 0.001)
    both = json.dumps(out[5])
    assert "loop detected" in both and "circuit breaker" in both


def test_health_shows_the_score_and_the_checkpoints(tmp_path, monkeypatch):
    s = scripted.gold_plating()
    play(s, tmp_path, monkeypatch, budget=4)
    h = server.session_health()
    assert h["testless_progress"]["new_lines"] > 0 and h["autonomy"]["stopped"]
    assert [c["action"] for c in h["autonomy"]["checkpoints"]] == [None, "brief", "stop"]


def test_the_hook_command_with_the_gate_on_and_a_damaged_state(tmp_path, monkeypatch):
    monkeypatch.setenv("RECKON_AUTONOMY_BUDGET_USD", "4")
    s = scripted.oscillating_refactor()
    for k, p in enumerate(s.replay(tmp_path / "s.jsonl")):
        if k < 14:
            hooks.record_tool_use(p)
        else:
            break
    assert "Reckon check-in" in json.loads(run(["post-tool-use"], p).stdout)["reason"]
    con = hooks.connect()
    con.execute("INSERT OR REPLACE INTO autonomy VALUES (?, 'not json')", (s.session_id,))
    con.commit()
    con.close()
    bad = run(["post-tool-use"], p)
    assert bad.returncode == 0 and "continue" not in bad.stdout


def test_a_session_that_did_nothing_has_no_score():
    assert progress.session_progress(parse_records([])) is None
