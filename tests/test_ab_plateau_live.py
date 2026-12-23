"""evals/ab_plateau_live.py: the sandbox really plateaus, and the A/B stays shut until calibration says so."""
import itertools
import json
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "evals"))

import ab_plateau_live as live  # noqa: E402
import small_ab as small  # noqa: E402
import stretcher_ab as ab  # noqa: E402

from reckon_mcp.synthetic import Session  # noqa: E402

MONEY = ("money", "return int(amount)", "return int(amount + type(amount)('0.5')) if amount else 0")
DISCOUNT = ("discounts", "return [amount - to_cents(amount * RATE) for amount in amounts]",
            "return [amount - (to_cents(amount * RATE) if quantity >= MINIMUM else 0)\n"
            "            for amount, (_, quantity) in zip(amounts, lines)]")
TAX = ("totals", "    net = sum(discounted(lines))\n    return net + to_cents(net * TAX)",
       "    return sum(net + to_cents(net * TAX) for net in discounted(lines))")
WRONG = [MONEY, DISCOUNT, ("discounts", "MINIMUM = 3", "MINIMUM = 4")]


@pytest.fixture
def box(tmp_path):
    b = tmp_path / "ab-b-r00"
    small.make_box(live.TEST, b, small.TREATMENT)
    return b


def change(box, name, old, new):
    p = box / f"shop/{name}.py"
    assert old in p.read_text()
    p.write_text(p.read_text().replace(old, new))


def suite(box):
    p = subprocess.run([box / ".venv/bin/pytest", "-q", "-p", "no:cacheprovider"], cwd=box, capture_output=True,
                       text=True, env={"PYTHONDONTWRITEBYTECODE": "1", "PATH": "/usr/bin:/bin"})
    return p.returncode, p.stdout


def failed(out):
    return tuple(x for x in out.splitlines() if x.startswith("FAILED"))


def test_only_all_three_fixes_together_raise_the_count(box, tmp_path):
    """Every other combination leaves the count at 2 or lower. One more fix moves which tests pass, except that fixing
    the discount first only changes what the failures say."""
    seen = {}
    for n in range(4):
        for fixes in itertools.combinations((MONEY, DISCOUNT, TAX), n):
            for f in ("money", "discounts", "totals"):
                shutil.copy(live.TEST.project / f"shop/{f}.py", box / f"shop/{f}.py")
            for f in fixes:
                change(box, *f)
            code, out = suite(box)
            seen[tuple(f[0] for f in fixes)] = (ab.gate.re.search(r"(\d+) passed", out), failed(out), code)
    passed = {k: int(m[1]) if m else 0 for k, (m, _, _) in seen.items()}
    assert passed.pop(("money", "discounts", "totals")) == 6 and passed[()] == 2 and max(passed.values()) == 2, passed
    assert len({x[1] for x in seen.values()}) == 8  # no two states fail with the same messages
    tests = {k: {x.split(" - ")[0] for x in lines} for k, (_, lines, _) in seen.items()}
    same = [(a, b) for a in tests for b in tests if len(b) == len(a) + 1 and set(a) < set(b) and tests[a] == tests[b]]
    assert same == [((), ("discounts",))]
    held = subprocess.run([box / ".venv/bin/python", "-c", live.HELD_OUT, live.HIDDEN], cwd=box, capture_output=True,
                          text=True)
    assert held.stdout.strip() == "12", held.stderr


def play_hook(box, steps):
    """Each edit made for real, the suite run, and the installed hook command given the same payload as from Claude."""
    s = Session("77777777-coupled", cwd=str(box.resolve())).user(live.PROMPT)
    hook = json.loads((box / ".claude/settings.json").read_text())["hooks"]["PostToolUse"][0]["hooks"][0]["command"]
    said = []
    for step in [None, *steps]:
        if step:
            change(box, *step)
            s.call("Edit", {"file_path": f"{s.cwd}/shop/{step[0]}.py", "old_string": step[1], "new_string": step[2]},
                   "Updated.")
        code, out = suite(box)
        s.call("Bash", {"command": "pytest -q"}, f"Exit code 1\n{out}" if code else out, is_error=bool(code))
    for p in s.payloads:
        said.append(subprocess.run(hook, shell=True, cwd=box, input=json.dumps(p), capture_output=True,
                                   text=True).stdout)
    path = box.parent / "t.jsonl"
    s.write(path)
    return said, ab.gate.strict_trips(path, s.cwd)


def test_the_plateau_rule_fires_on_the_third_flat_cycle(box):
    said, trips = play_hook(box, WRONG)
    assert [bool(x.strip()) for x in said] == [False] * 6 + [True] and trips == 1
    assert "3 edit-and-check cycles in a row without a test passing" in said[-1] and "best 2/6" in said[-1]
    assert live.trips(box) == {"hook_plateau_trips": 1, "hook_trips": 1}


def test_three_right_fixes_in_a_row_are_not_a_plateau(box):
    said, trips = play_hook(box, [MONEY, DISCOUNT, TAX])
    assert not any(x.strip() for x in said) and trips == 0


def test_building_the_control_leaves_the_treatments_hook_state_alone(box):
    play_hook(box, WRONG)
    small.make_box(live.TEST, box.with_name("ab-a-r00"), small.CONTROL)
    assert live.trips(box)["hook_plateau_trips"] == 1
    assert not (box.with_name("ab-a-r00") / ".claude").exists()


# ---- the gate -----------------------------------------------------------------------------------------


def calibration(plateaus, dropped=0):
    return [{"kind": "run", "instance_id": i, "stratum": s, "arm": a, "cost_usd": 0.04, "green": False,
             "plateaus": int(k < plateaus)} if k < 5 - dropped else
            {"kind": "dropped", "instance_id": i, "stratum": s, "arm": a, "cost_usd": 0.0}
            for k, (i, s, a) in enumerate(live.CALIBRATION)]


@pytest.mark.parametrize("rows,why", [([], "0 of 5 calibration runs are in"), (calibration(4)[:4], "4 of 5"),
                                      (calibration(0), "0 of 5 calibration runs plateaued"),
                                      (calibration(1), "1 of 5 calibration runs plateaued"),
                                      (calibration(1, dropped=2), "1 of 5 calibration runs plateaued")])
def test_the_ab_stays_locked_below_two_of_five(monkeypatch, tmp_path, rows, why):
    out = tmp_path / "out.jsonl"
    out.write_text("".join(json.dumps(r) + "\n" for r in rows))
    monkeypatch.setattr(small, "run_one", lambda *a: pytest.fail("a run was started"))
    with pytest.raises(SystemExit, match=f"LOCKED: {why}"):
        small.run_all(live.TEST, out, guard=lambda: None)
    assert len(ab.read_rows(out)) == len(rows)


def test_calibration_runs_that_our_setup_blocked_keep_it_locked():
    rows = [{**r, "suite_runs": int(k > 1), "test_commands_refused": 1} for k, r in enumerate(calibration(5))]
    with pytest.raises(SystemExit, match="LOCKED: our setup kept 2 calibration runs"):
        live.ready(rows)
    live.ready([rows[1], *calibration(5)[:1], *rows[2:]])


def test_two_of_five_open_it_and_calibration_runs_stay_out_of_the_result(monkeypatch, tmp_path):
    out = tmp_path / "out.jsonl"
    out.write_text("".join(json.dumps(r) + "\n" for r in calibration(2)))
    monkeypatch.setattr(ab, "STOP", threading.Event())
    monkeypatch.setattr(ab.gate, "ROOT", tmp_path / "box")
    monkeypatch.setattr(small, "run_one", lambda _t, task, stratum, arm, _m: (
        {"kind": "run", "instance_id": task["instance_id"], "stratum": stratum, "arm": arm, "cost_usd": 0.05,
         "turns": [12], "stops": [""], "visible_pass": True, "plateaus": 1, "hook_plateau_trips": int(arm == "b"),
         "hook_trips": int(arm == "b"), "green": arm == "b" or task["instance_id"] < "r05"}, {}))
    small.run_all(live.TEST, out, guard=lambda: None)
    r = live.report(ab.read_rows(out))
    assert r["calibration"]["open"] and r["pass"]
    assert r["all_runs"]["solved"] == {"control": "5/15", "treatment": "15/15", "p": 0.0002}
    assert r["treatment_hook"] == {"hook_plateau_trips": 15, "hook_trips": 15, "silent_on_a_plateau": 0}
    assert r["total_usd"] == 1.7


def test_the_report_before_the_gate_opens_is_only_the_calibration():
    assert live.report(calibration(1)) == {"calibration": {"runs": 5, "of": 5, "plateaued": 1, "needed": 2,
                                                            "blocked": 0,
                                                            "open": False}}
