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
    s = patching_plateau()
    s.cwd = str(tmp_path)
    outs = [hooks.hook_output(p, hooks.record_tool_use({**p, "cwd": str(tmp_path)}))
            for p in s.replay(tmp_path / "t.jsonl")]
    assert [i for i, o in enumerate(outs) if o] == [7]
    ctx = outs[7]["hookSpecificOutput"]["additionalContext"]
    assert ctx.startswith("Reckon circuit breaker: 3 edit-and-test cycles in a row")
    assert "Stop patching `/work/demo/shop/cart.py`, `/work/demo/shop/pricing.py`. Your last 3 edits did not " \
           "move the passing tests (1/4)." in ctx
    assert "Environment:" in ctx and "git diff --stat" in ctx
