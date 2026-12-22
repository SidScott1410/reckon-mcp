"""Patching plateaus: three edit -> test cycles in a row that never raise the passing-test count."""
import pytest

from reckon_mcp import hooks
from reckon_mcp.ledger import audit_file
from reckon_mcp.plateau import PlateauTracker, is_test_file, parse_test_counts
from reckon_mcp.synthetic import Session, _shop_run, patching_plateau, plateau_progress

SRC, CART, TEST = "/w/shop/pricing.py", "/w/shop/cart.py", "/w/tests/test_shop.py"
RUN = "python -m pytest -q"


def run(t: PlateauTracker, failing: str, total: int = 4, cmd: str = RUN) -> bool:
    out = _shop_run(failing, total) if failing else f"{total} passed in 0.1s"
    return t.observe("Bash", {"command": cmd}, out, bool(failing))


def edit(t: PlateauTracker, path: str = SRC, error: bool = False) -> bool:
    return t.observe("Edit", {"file_path": path}, "Updated.", error)


@pytest.mark.parametrize("text,counts", [
    ("FAILED t.py::a - x\n1 failed, 3 passed in 0.12s", (3, 4)),
    ("==== 2 failed, 1 passed, 1 error in 0.2s ====", (1, 4)),
    ("....\n4 passed, 1 skipped in 0.01s", (4, 4)),
    ("Ran 4 tests in 0.001s\n\nFAILED (failures=1, errors=1)", (2, 4)),
    ("Ran 4 tests in 0.0s\n\nOK", (4, 4)),
    ("..F\n=== FAILURES ===\n___ test_a ___", None),  # cut off by head: unknown, not zero
    ("command not found: pytest", None),
])
def test_parse_test_counts(text, counts):
    assert parse_test_counts(text) == counts


def test_is_test_file():
    assert all(map(is_test_file, ["tests/test_a.py", "src/test_utils.py", "pkg/conftest.py", "web/a.test.ts"]))
    assert not any(map(is_test_file, ["calc.py", "src/contest.py", "shop/cart.py"]))


def test_three_flat_cycles_trip():
    t = PlateauTracker()
    assert not run(t, "ab")  # baseline 2/4
    assert not edit(t) and not run(t, "ac")  # 1 flat
    assert not edit(t, CART) and not run(t, "bc")  # 2 flat, across two files
    assert not edit(t)
    assert run(t, "abc")  # 3 flat (a drop counts): trip
    assert t.files == [CART, SRC] and (t.last_passed, t.last_total) == (1, 4)


def test_progress_resets():
    t = PlateauTracker()
    run(t, "ab")
    edit(t), run(t, "ac")
    edit(t), run(t, "c")  # 3/4: progress
    assert t.flat == 0
    edit(t), run(t, "d")
    assert not (edit(t) or run(t, "d")) and t.flat == 2


def test_green_resets():
    t = PlateauTracker()
    run(t, "ab"), edit(t), run(t, "ab"), edit(t), run(t, "")
    assert t.flat == 0


@pytest.mark.parametrize("look", [
    ("Read", {"file_path": TEST}),
    ("Bash", {"command": "cat tests/test_shop.py"}),
    ("Bash", {"command": "which python pytest"}),
    ("Bash", {"command": "ls shop/__pycache__"}),
    ("Bash", {"command": "python -c 'import shop.pricing as p; print(p.__file__)'"}),
    ("Bash", {"command": "pip show pytest"}),
])
def test_reading_the_test_or_checking_the_environment_resets(look):
    t = PlateauTracker()
    run(t, "ab"), edit(t), run(t, "ac"), edit(t), run(t, "bc")
    assert t.flat == 2
    t.observe(*look, "...", False)
    assert t.flat == 0
    edit(t)
    assert not run(t, "abc")


def test_rerun_without_an_edit_is_not_a_cycle():
    t = PlateauTracker()
    run(t, "ab")
    for _ in range(5):
        assert not run(t, "ac")  # bash_retry's territory, not a plateau
    assert t.flat == 0


def test_failed_edit_and_test_file_edit():
    t = PlateauTracker()
    run(t, "ab"), edit(t), run(t, "ac")
    edit(t, error=True)  # refused/failed edit: no cycle
    assert not run(t, "bc") and t.flat == 1
    edit(t, TEST)  # the target moved
    assert t.flat == 0


def test_selected_runs_and_resized_suites_are_not_compared():
    t = PlateauTracker()
    run(t, "ab"), edit(t), run(t, "ac"), edit(t)
    assert not run(t, "a", cmd=RUN + " -k test_a") and t.flat == 1  # a selection: ignored
    assert not run(t, "ab", total=6) and t.flat == 0  # new suite size: a fresh baseline
    edit(t), run(t, "ab", total=6)
    assert t.flat == 1


def test_widening_past_the_working_set_starts_over():
    t = PlateauTracker()
    run(t, "ab")
    for f in ("/w/a.py", "/w/b.py", "/w/c.py"):
        edit(t, f), run(t, "ab")
    assert t.flat == 3
    edit(t, "/w/d.py"), run(t, "ab")
    assert t.flat == 1 and t.files == ["/w/d.py"]


def test_state_round_trips():
    t = PlateauTracker()
    run(t, "ab"), edit(t), run(t, "ac")
    assert PlateauTracker.from_dict(t.as_dict()) == t


def test_ledger_labels_the_plateau(tmp_path):
    r = audit_file(patching_plateau().write(tmp_path / "p.jsonl"))
    (lp,) = r.loops
    assert lp.kind == "patching_plateau" and lp.trip_index == 7
    assert lp.signature == "/work/demo/shop/cart.py, /work/demo/shop/pricing.py"
    assert "Stop patching" in lp.advice and "2/4" not in lp.advice and "1/4" in lp.advice
    assert not audit_file(plateau_progress().write(tmp_path / "q.jsonl")).loops


def test_requested_repeats_are_excused(tmp_path):
    s = Session("88888888-asked").user("Tweak pricing.py and re-run pytest 5 times; I want to see if it's flaky.")
    s.call("Bash", {"command": RUN}, _shop_run("ab"), is_error=True)
    for k in range(5):
        s.call("Edit", {"file_path": SRC, "old_string": f"#{k}", "new_string": f"#{k + 1}"}, "Updated.")
        s.call("Bash", {"command": RUN}, _shop_run("ab" if k % 2 else "ac"), is_error=True)
    assert not [lp for lp in audit_file(s.write(tmp_path / "a.jsonl")).loops if lp.kind == "patching_plateau"]


def test_hook_trips_with_the_fresh_eyes_brief(tmp_path):
    s = patching_plateau().relocate(str(tmp_path))
    outs = [hooks.hook_output(p, hooks.record_tool_use(p))
            for p in s.replay(tmp_path / "t.jsonl")]
    assert [i for i, o in enumerate(outs) if o] == [7]
    ctx = outs[7]["hookSpecificOutput"]["additionalContext"]
    assert ctx.startswith("Reckon circuit breaker: 3 edit-and-check cycles in a row without a test passing that "
                          "didn't before (best 2/4, now 1/4).")
    assert "Stop patching `shop/cart.py`, `shop/pricing.py`. Your last 3 edits did not " \
           "move the passing tests (1/4)." in ctx
    assert "Environment:" in ctx and "git diff --stat" in ctx


# ---- regressions from the v0.2.0 review


@pytest.mark.parametrize("cmd", [
    "python -m pytest -q --import-mode=importlib",
    "env PYTHONPATH=src python -m pytest -q",
    "python -m pytest -q -W error::DeprecationWarning",
    "cd /w && python -m pytest -q",
    "python -m pytest -q && git commit -qm 'fix which bug'",
])
def test_ordinary_test_commands_are_compared_and_never_reset(cmd):
    t = PlateauTracker()
    run(t, "ab", cmd=cmd)
    tripped = [edit(t) or run(t, f, cmd=cmd) for f in ("ac", "bc", "abc")]
    assert tripped == [False, False, True]


@pytest.mark.parametrize("cmd,looking", [
    ("which python3 pytest", True), ("command -v pytest", True), ("env", True), ("env | grep PY", True),
    ("pip show pytest", True), ("python3 -m pip list", True), ("python3 -V", True), ("pytest --version", True),
    ("ls -la shop/__pycache__", True), ("find . -name '*.pyc'", True), ("cat tests/test_shop.py", True),
    ("grep -n tax tests/test_shop.py", True), ("cd /w && sed -n 1,40p tests/test_shop.py", True),
    ("python -c 'import shop.pricing as p; print(p.__file__)'", True),
    ("env PYTHONPATH=src pytest", False), ("pytest --import-mode=importlib", False), ("cat shop/cart.py", False),
    ("git commit -m 'fix which bug'", False), ("python -m pytest -q", False), ("grep -rn TAX shop", False),
])
def test_looks(cmd, looking):
    from reckon_mcp.plateau import looks
    assert looks(cmd) is looking


def test_project_under_a_tests_folder():
    root = "/Users/me/tests/proj"
    t = PlateauTracker(root=root)
    run(t, "ab")
    for f in ("ac", "bc"):
        t.observe("Edit", {"file_path": f"{root}/shop/cart.py"}, "Updated.", False)
        run(t, f)
    t.observe("Edit", {"file_path": f"{root}/shop/cart.py"}, "Updated.", False)
    assert run(t, "abc")
    assert is_test_file(f"{root}/tests/test_shop.py", root) and not is_test_file(f"{root}/shop/cart.py", root)


def test_a_swinging_count_is_still_a_plateau():
    t = PlateauTracker()
    run(t, "ab")  # 2/4: the best so far
    results = [edit(t) or run(t, f) for f in ("abc", "ab", "abc")]  # 1, 2, 1: never beats 2
    assert results == [False, False, True]


def test_state_from_another_version_is_tolerated():
    t = PlateauTracker.from_dict({"flat": 2, "cycles": 9, "last_passed": 1, "last_total": 4})
    assert t.flat == 2 and t.best_passed is None


def test_counts_with_reruns_and_colour():
    assert parse_test_counts("\x1b[31m1 failed\x1b[0m, \x1b[32m3 passed\x1b[0m, 1 rerun in 0.1s") == (3, 4)


def test_hook_survives_an_old_plateau_table(tmp_path, monkeypatch):
    import sqlite3

    from reckon_mcp.synthetic import bash_retry_loop
    monkeypatch.setenv("RECKON_STATE_DIR", str(tmp_path / "st"))
    (tmp_path / "st").mkdir()
    con = sqlite3.connect(tmp_path / "st" / "state.sqlite3")
    con.execute("CREATE TABLE plateau (session_id TEXT PRIMARY KEY, state TEXT)")  # a dev build's schema
    con.execute("INSERT INTO plateau VALUES (?, ?)", ("33333333-bash-retry", '{"bogus": 1, "flat": "x"}'))
    con.commit()
    con.close()
    s = bash_retry_loop()
    fired = [i for i, p in enumerate(s.replay(tmp_path / "t.jsonl"))
             if hooks.hook_output(p, hooks.record_tool_use(p))]
    assert fired and fired[0] == 5  # the v0.1 rule still fires where it always did


def test_repeat_trips_get_a_reminder_not_the_whole_brief(tmp_path):
    from reckon_mcp.synthetic import bash_retry_loop
    msgs = [hooks.hook_output(p, hooks.record_tool_use(p)) for p in bash_retry_loop().replay(tmp_path / "t.jsonl")]
    texts = [m["hookSpecificOutput"]["additionalContext"] for m in msgs if m]
    assert len(texts) >= 2 and "Environment:" in texts[0]
    assert all("still applies" in t and "Environment:" not in t for t in texts[1:])


def test_django_and_sympy_runners_are_test_runs():
    from reckon_mcp.ledger import _runs_tests

    assert _runs_tests("cd tests && ./runtests.py admin_views --parallel 1")
    assert _runs_tests("python tests/runtests.py model_fields")
    assert _runs_tests("bin/test sympy/core/tests/test_basic.py")
    assert not _runs_tests("ls bin/tests_data")


def test_sympy_summary_is_parsed():
    out = ("____ sympy/core/tests/test_x.py:test_a ____\n"
           "tests finished: 10 passed, 1 failed, 2 exceptions, in 1.20 seconds\nDO *NOT* COMMIT!")
    assert parse_test_counts(out) == (10, 13)
    assert parse_test_counts("tests finished: 4 passed, in 0.10 seconds") == (4, 4)
    assert parse_test_counts("tests finished: 3 passed, 1 skipped, 1 expected to fail, in 0.10 seconds") == (3, 3)


def test_sympy_summary_as_it_is_really_printed():
    """Verbatim from SWE-bench runs: padded with `=`, or with a leading space and wrapped after a comma."""
    assert parse_test_counts("=== tests finished: 94 passed, 2 failed, 4 expected to fail, in 1.70 seconds ===") \
        == (94, 96)
    wrapped = (" tests finished: 1158 passed, 13 failed, 19 skipped, 24 expected to fail, \n"
               "4 exceptions, in 11.73 seconds \nDO *NOT* COMMIT!")
    assert parse_test_counts(wrapped) == (1158, 1175)
    but_passed = (" tests finished: 898 passed, 21 skipped, 8 expected to fail, \n"
                  "1 expected to fail but passed, 4 exceptions, in 4.37 seconds ")
    assert parse_test_counts(but_passed) == (898, 902)


def test_django_summary_is_parsed():
    out = "Ran 12 tests in 0.034s\n\nFAILED (failures=2, errors=1, skipped=1)"
    assert parse_test_counts(out) == (9, 12)
