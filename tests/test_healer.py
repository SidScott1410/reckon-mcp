"""`reckon heal`: mining past sessions and writing CLAUDE.md guardrails idempotently."""
import io
import os

from reckon_mcp.healer import BEGIN, END, HEADING, heal, main, render_block, update_claude_md
from reckon_mcp.synthetic import Session, bash_retry_loop, clean_feature, patching_plateau

NOT_FOUND = "Exit code 127\n(eval):1: command not found: python"


def projects_dir(tmp_path):
    return tmp_path / "projects"


def write_session(tmp_path, s: Session, repo) -> None:
    s.relocate(str(repo))
    folder = projects_dir(tmp_path) / str(os.path.realpath(repo)).replace("/", "-").replace(".", "-").replace("_", "-")
    s.write(folder / f"{s.session_id}.jsonl")


def python_not_found(sid: str) -> Session:
    s = Session(sid).user("Run the script.")
    s.call("Bash", {"command": "python script.py"}, NOT_FOUND, is_error=True)
    s.call("Bash", {"command": "python3 script.py"}, "ok")
    return s


def stale_loop(sid: str) -> Session:
    s = bash_retry_loop()
    s.session_id = sid
    for r in s.records:
        r["sessionId"] = sid
    s.call("Bash", {"command": "find . -name __pycache__ -exec rm -rf {} +"}, "")
    s.call("Bash", {"command": "cd /work/demo && python -m pytest -q tests/test_calc.py"}, "4 passed in 0.1s")
    return s


def repo(tmp_path, name="repo"):
    d = tmp_path / name
    d.mkdir(exist_ok=True)
    return d


def run_heal(tmp_path, r, **kw):
    out = io.StringIO()
    res = heal(str(r), transcripts=str(projects_dir(tmp_path)), out=out, **kw)
    return res, out.getvalue()


def test_mines_ranks_and_dedups_across_sessions(tmp_path):
    r = repo(tmp_path)
    for i in range(3):
        write_session(tmp_path, python_not_found(f"nf{i}-0000"), r)
    for i in range(2):
        write_session(tmp_path, stale_loop(f"sl{i}-0000"), r)
    write_session(tmp_path, clean_feature(), r)
    res, out = run_heal(tmp_path, r)
    assert res["sessions"] == 6
    top = [line for line in out.splitlines() if line.startswith("  1.") or line.startswith("  2.")]
    assert "Claude stalled 2 times on `python -m pytest`" in top[0]
    assert "Every time, deleting stale bytecode in `__pycache__` ended it." in top[0]
    assert "`python` isn't installed here: 3 commands failed" in top[1] and "`python3` worked." in top[1]
    # one rule per pattern, however many sessions it recurred in
    assert len(res["rules"]) == 2
    assert res["rules"][1] == "Use `python3`, not `python`: `python` is not installed here. (reckon: 3× in 3 sessions)"
    assert "Preview only" in out and not (r / "CLAUDE.md").exists()


def test_one_off_errors_are_not_rules(tmp_path):
    r = repo(tmp_path)
    write_session(tmp_path, python_not_found("nf0-0000"), r)  # once, in one session
    res, out = run_heal(tmp_path, r)
    assert res["rules"] == [] and "No recurring traps found" in out


def test_scoped_to_the_repo_unless_all(tmp_path):
    a, b = repo(tmp_path, "a"), repo(tmp_path, "a-b")  # a-b's folder name starts with a's
    for i in range(2):
        write_session(tmp_path, python_not_found(f"b{i}-0000"), b)
    assert run_heal(tmp_path, a)[0]["sessions"] == 0
    res = heal(str(a), all_projects=True, transcripts=str(projects_dir(tmp_path)), out=io.StringIO())
    assert res["sessions"] == 2 and res["rules"]


def test_plateau_becomes_a_rule(tmp_path):
    r = repo(tmp_path)
    write_session(tmp_path, patching_plateau(), r)
    res, _ = run_heal(tmp_path, r)
    assert res["rules"][0].startswith("When an edit to `shop/cart.py, shop/pricing.py` "
                                      "doesn't raise the number of passing tests")


def test_apply_is_idempotent_and_keeps_other_text(tmp_path):
    r = repo(tmp_path)
    for i in range(2):
        write_session(tmp_path, python_not_found(f"nf{i}-0000"), r)
    md = r / "CLAUDE.md"
    md.write_text("# Project\n\nUse tabs.\n")
    res, _ = run_heal(tmp_path, r, apply=True)
    first = md.read_text()
    assert res["written"] and first.startswith("# Project\n\nUse tabs.\n\n" + HEADING)
    assert first.count(BEGIN) == 1 and first.endswith(END + "\n")
    res, out = run_heal(tmp_path, r, apply=True)
    assert not res["written"] and "already up to date" in out and md.read_text() == first
    # new history replaces the block in place; text after it survives
    md.write_text(first + "\n## Notes\n\nkeep me\n")
    write_session(tmp_path, python_not_found("nf2-0000"), r)
    run_heal(tmp_path, r, apply=True)
    third = md.read_text()
    assert third.count(HEADING) == 1 and "3× in 3 sessions" in third and third.endswith("## Notes\n\nkeep me\n")


def test_update_claude_md_cases():
    block = render_block(["a rule"])
    assert update_claude_md("", ["a rule"]) == block
    assert update_claude_md("x", ["a rule"]) == "x\n\n" + block
    assert update_claude_md("x\n", ["a rule"]) == "x\n\n" + block
    assert update_claude_md("x\n\n", ["a rule"]) == "x\n\n" + block
    once = update_claude_md("x\n", ["old"])
    assert update_claude_md(once, ["a rule"]) == "x\n\n" + block


def test_cli(tmp_path, capsys):
    r = repo(tmp_path)
    assert main(["heal", "--project-dir", str(r), "--transcripts", str(projects_dir(tmp_path))]) == 0
    assert "reckon heal: 0 sessions" in capsys.readouterr().out


def test_unpaired_markers_refuse_instead_of_eating_text(tmp_path):
    r = repo(tmp_path)
    for i in range(2):
        write_session(tmp_path, python_not_found(f"nf{i}-0000"), r)
    md = r / "CLAUDE.md"
    md.write_text(f"# P\n\n{HEADING}\n\n{BEGIN}\n- old rule\n\n## My notes\n\nkeep me\n")  # END deleted by hand
    res, out = run_heal(tmp_path, r, apply=True)
    assert not res["written"] and "Not writing" in out and "keep me" in md.read_text()
    res, out = run_heal(tmp_path, r, apply=True)
    assert md.read_text().count("keep me") == 1


def test_ephemeral_runners_are_not_suggested(tmp_path):
    r = repo(tmp_path)
    for i in range(2):
        s = Session(f"nm{i}-0000").user("Test it.")
        s.call("Bash", {"command": "python3 -m pytest -q"}, "Exit code 1\nNo module named 'yaml'", is_error=True)
        s.call("Bash", {"command": "$S/venv/bin/python -m pytest -q tests/test_a.py"}, "3 passed in 0.1s")
        write_session(tmp_path, s, r)
    res, _ = run_heal(tmp_path, r)
    assert res["rules"] and all("$S" not in x for x in res["rules"])


def import_error(sid: str, works: str, fails: str = "python -m pytest -q") -> Session:
    s = Session(sid).user("Test it.")
    s.call("Bash", {"command": fails}, "Exit code 2\nE   ModuleNotFoundError: No module named 'till'", is_error=True)
    return s.call("Bash", {"command": works}, "3 passed in 0.1s")


def test_a_missing_pythonpath_is_named_in_the_rule(tmp_path):
    """The runner is the same with and without it, so it used to say "find the project's own interpreter"."""
    r = repo(tmp_path)
    for i, works in enumerate(("PYTHONPATH=src python -m pytest -q",
                               "cd /work/demo && PYTHONPATH=./src python -m pytest",
                               "export PYTHONPATH=/work/demo/src && python -m pytest -q")):
        write_session(tmp_path, import_error(f"pp{i}-0000", works), r)
    res, _ = run_heal(tmp_path, r)
    assert res["rules"] == ["Run tests with `PYTHONPATH=src python -m pytest`; without that PYTHONPATH they fail with "
                            "`No module named till`. (reckon: 3× in 3 sessions)"]


def test_a_pythonpath_that_holds_for_one_run_only_is_not_suggested():
    from pathlib import Path

    from reckon_mcp.healer import _import_path
    p = Path("/nowhere/demo")
    for cmd in ("PYTHONPATH=/tmp/x pytest", "PYTHONPATH=$S/src pytest", "PYTHONPATH=~/lib pytest", "pytest",
                "PYTHONPATH=src:/tmp/x pytest", 'PYTHONPATH="a b" pytest'):
        assert _import_path(cmd, p) == "", cmd
    for cmd in ("PYTHONPATH=src pytest", "PYTHONPATH=$PWD/src/ pytest", 'env PYTHONPATH="src:$PYTHONPATH" pytest',
                "PYTHONPATH=/nowhere/demo/src pytest"):
        assert _import_path(cmd, p) == "src", cmd


def test_every_path_in_a_signature_is_made_relative(tmp_path):
    from pathlib import Path

    from reckon_mcp.healer import _rel
    proj = Path(os.path.realpath(tmp_path))
    sig = f"{proj}/shop/cart.py, {proj}/shop/pricing.py"
    assert _rel(sig, proj) == "shop/cart.py, shop/pricing.py"
    assert _rel("/elsewhere/a.py", proj) == "/elsewhere/a.py"


def test_test_part_skips_a_cd_into_a_folder_named_pytest():
    from reckon_mcp.healer import _test_part
    assert _test_part("cd /src/pytest-plugin && python -m pytest -q tests/x.py | tail") == "python -m pytest"


def test_test_part_keeps_a_script_runner_and_drops_its_labels():
    from reckon_mcp.healer import _test_part
    assert _test_part("./tests/runtests.py queries.test_tmpx --parallel 1") == "./tests/runtests.py"
    assert _test_part("python tests/runtests.py queries -v 2") == "python tests/runtests.py"
    assert _test_part("bin/test -C sympy/stats") == "bin/test"


def test_a_runner_that_also_failed_is_not_suggested(tmp_path):
    r = repo(tmp_path)
    for i in range(2):
        s = Session(f"dj{i}-0000").user("Test it.")
        s.call("Bash", {"command": "./tests/runtests.py lint_checks"}, "Exit code 1\nNo module named 'flake8'",
               is_error=True)
        s.call("Bash", {"command": "./tests/runtests.py queries.test_tmpx"},
               "Ran 3 tests in 0.1s\n\nOK")
        write_session(tmp_path, s, r)
    res, _ = run_heal(tmp_path, r)
    assert not any("Run tests with" in x for x in res["rules"]), res["rules"]


def test_a_missing_lint_tool_is_not_a_runner_rule(tmp_path):
    r = repo(tmp_path)
    for i in range(2):
        s = Session(f"fl{i}-0000").user("Lint it.")
        s.call("Bash", {"command": "python -m flake8 src/a.py"}, "Exit code 1\nNo module named flake8", is_error=True)
        s.call("Bash", {"command": ".venv/bin/pytest -q"}, "3 passed in 0.1s")
        write_session(tmp_path, s, r)
    res, _ = run_heal(tmp_path, r)
    assert not any("flake8" in x for x in res["rules"]), res["rules"]


def test_full_suite_is_told_apart_from_a_targeted_run():
    from reckon_mcp.healer import full_suite

    for cmd in ("pytest -q", "python -m pytest -x --maxfail 1", "pytest tests/", "cd /x && pytest -q 2>&1 | tail -5",
                "./tests/runtests.py --parallel 1", "npm test"):
        assert full_suite(cmd), cmd
    for cmd in ("pytest tests/test_a.py", "pytest -k foo", "pytest -m slow", "pytest -m 'not slow'", "pytest src/foo",
                "python -m pytest tests/unit", "./tests/runtests.py queries", "bin/test sympy/core", "ls tests"):
        assert not full_suite(cmd), cmd


def test_slow_full_suites_become_a_rule_but_quick_or_rare_ones_do_not(tmp_path):
    from reckon_mcp.healer import plan_heal
    from reckon_mcp.synthetic import Session

    def history(name, seconds, runs):
        s = Session(name)
        for _ in range(runs):
            s.call("Bash", {"command": "pytest -q"}, f"900 passed in {seconds}s")
        s.write(tmp_path / name / "p" / "a.jsonl")
        return plan_heal(str(tmp_path), True, str(tmp_path / name)).rules

    (rule,) = history("slow", 95.0, 3)
    assert "takes about 1.6 minutes" in rule and "`pytest`" in rule
    assert history("quick", 5.0, 3) == [] and history("rare", 95.0, 2) == []
