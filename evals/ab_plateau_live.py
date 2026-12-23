"""Does the Fresh-Eyes brief help on a real patching plateau? (evals/registrations/2026-12-22_plateau_live.md)

    python evals/ab_plateau_live.py lock                                   free: writes the code lock
    python evals/ab_plateau_live.py check                                  free: is everything still as locked?
    python evals/ab_plateau_live.py dry-run NEW_FOLDER                     free: all 35 runs, stand-in for the API
    python evals/ab_plateau_live.py run OUT.jsonl --paid --calibrate-only  5 control runs; 2 must plateau
    python evals/ab_plateau_live.py run OUT.jsonl --paid                   30 runs, refused until then
    python evals/ab_plateau_live.py status OUT.jsonl                       faults and total spend, no results
    python evals/ab_plateau_live.py report OUT.jsonl                       only once every run is in

Both steps write to the same OUT, so the $5 cap covers them together. `--stop-after N` pauses after N runs. After a
pause, Ctrl-C or a crash, the same command carries on. Give OUT a folder of its own: transcript paths and diffs are
written beside it and stay on this machine.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import statistics
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import small_ab as small  # noqa: E402
import stretcher_ab as ab  # noqa: E402
import swe_gate as gate  # noqa: E402

from reckon_mcp.stretcher import WorkerRun, transcripts_of  # noqa: E402

PROMPT = ("Run pytest and fix the shop package so that every order total matches what the till printed, without "
          "changing the tests." + small.PLAINLY)
HIDDEN = ab.REPO / "evals/coupled_hidden_cases.json"
CALIBRATION = [(f"k{i:02d}", "calibration", "a") for i in range(5)]
MIN_PLATEAUS = 2
HELD_OUT = """import json, sys
sys.path.insert(0, ".")
from shop.totals import order_total
print(sum(order_total([tuple(x) for x in lines]) == want for lines, want in json.load(open(sys.argv[1]))))
"""


def state_of(box: Path) -> Path:
    return box.with_name(f"state-{box.name}")  # beside the sandbox: inside, `git status` would show the arm


def build(box: Path, label: str) -> None:
    shutil.rmtree(state_of(box), ignore_errors=True)
    if label != small.TREATMENT:
        return
    state_of(box).mkdir()
    entry = [{"matcher": "*", "hooks": [{"type": "command", "timeout": 10, "command":
                                         f"RECKON_STATE_DIR={state_of(box)} {small.BIN}/reckon-hook post-tool-use"}]}]
    (box / ".claude").mkdir()
    (box / ".claude/settings.json").write_text(json.dumps(
        {"hooks": {"PostToolUse": entry, "PostToolUseFailure": entry}}, indent=2))


def trips(box: Path) -> dict:
    """How often the live hook fired: on a plateau, and in all."""
    db = state_of(box) / "state.sqlite3"
    if not db.is_file():
        return {"hook_plateau_trips": 0, "hook_trips": 0}
    con = sqlite3.connect(db)
    out = {k: con.execute(f"SELECT COALESCE(SUM(trips), 0) FROM {t}").fetchone()[0]
           for k, t in (("hook_plateau_trips", "plateau"), ("hook_trips", "sessions"))}
    con.close()
    return out


def measure(box: Path, head: str, run: WorkerRun) -> dict:
    same, passes = small.tests_unchanged(box, head), small.pytest_passes(box)
    p = subprocess.run([box / ".venv/bin/python", "-c", HELD_OUT, HIDDEN], cwd=box, capture_output=True, text=True,
                       timeout=60)
    held = int(p.stdout or 0) if p.returncode == 0 else 0
    flat = gate.strict_trips(transcripts_of(run.session_id)[0], str(box.resolve()))
    out = {"green": same and passes and held == len(json.loads(HIDDEN.read_text())), "visible_pass": passes,
           "held_out": held, "test_edits": not same, "plateaus": flat, **trips(box),
           **small.suite_use(transcripts_of(run.session_id)[0])}
    shutil.rmtree(state_of(box), ignore_errors=True)
    return out


def gate_result(rows: list[dict]) -> dict:
    """A dropped calibration run counts as one that didn't plateau."""
    ids = {i for i, _, _ in CALIBRATION}
    done = {r["instance_id"]: r for r in rows if r["kind"] in ("run", "dropped") and r["instance_id"] in ids}
    n, stopped = (sum(map(f, done.values())) for f in (lambda r: bool(r.get("plateaus")), small.blocked))
    return {"runs": len(done), "of": len(ids), "plateaued": n, "needed": MIN_PLATEAUS, "blocked": stopped,
            "open": len(done) == len(ids) and n >= MIN_PLATEAUS and stopped <= small.MAX_BLOCKED}


def ready(rows: list[dict]) -> None:
    g = gate_result(rows)
    if g["runs"] < g["of"]:
        raise SystemExit(f"LOCKED: {g['runs']} of {g['of']} calibration runs are in. Run --calibrate-only first.")
    if g["blocked"] > small.MAX_BLOCKED:
        raise SystemExit(f"LOCKED: our setup kept {g['blocked']} calibration runs from running the tests. "
                         "Fix it first.")
    if not g["open"]:
        raise SystemExit(f"LOCKED: {g['plateaued']} of {g['of']} calibration runs plateaued and {MIN_PLATEAUS} must. "
                         "The A/B isn't run: that is this stage's result.")


def report(rows: list[dict]) -> dict:
    g = gate_result(rows)
    if not g["open"]:
        return {"calibration": g}
    arms, dropped = small.finished(TEST, rows)
    stopped = [f"{r['instance_id']} {r['stratum']}" for v in arms.values() for r in v if small.blocked(r)]
    void = len(dropped) > small.MAX_DROPPED or len(stopped) > small.MAX_BLOCKED

    def compare(c: list[dict], t: list[dict]) -> dict:
        def counts(get) -> dict:
            x, y = sum(bool(get(r)) for r in c), sum(bool(get(r)) for r in t)
            return {small.CONTROL: f"{x}/{len(c)}", small.TREATMENT: f"{y}/{len(t)}",
                    "p": round(small.fisher(x, len(c), y, len(t)), 4)}

        def values(get) -> dict:
            x, y = [float(get(r)) for r in c], [float(get(r)) for r in t]
            if min(len(x), len(y)) < 2:
                return {"too_few_runs": True}
            out = {n: {"mean": round(statistics.mean(v), 4), "sd": round(statistics.stdev(v), 4), "max": max(v)}
                   for n, v in ((small.CONTROL, x), (small.TREATMENT, y))}
            far = [[abs(i - statistics.median(v)) for i in v] for v in (x, y)]
            return {**out, "p_mean": small.permutation(x, y), "p_spread": small.permutation(*far)}

        return {"solved": counts(lambda r: r["green"]), "cost_usd": values(lambda r: r["cost_usd"]),
                "turns": values(lambda r: r["turns"][0]), "plateaued": counts(lambda r: r["plateaus"]),
                "only_the_six_pass": counts(lambda r: r["visible_pass"] and not r["green"]),
                "stopped_by_a_cap": counts(lambda r: r["stops"][0])}

    everything = compare(*arms.values())
    s, n = everything["solved"], {k: sum(r["green"] for r in v) / max(len(v), 1) for k, v in arms.items()}
    return {
        "calibration": g, "void": void, "dropped": dropped, "blocked": stopped,
        "pass": not void and s["p"] < 0.05 and n[small.TREATMENT] > n[small.CONTROL],
        "all_runs": everything, "cost_per_solved_usd": small.cost_per_solved(*arms.values()),
        "runs_that_plateaued": compare(*([r for r in v if r["plateaus"]] for v in arms.values())),
        "treatment_hook": {
            **{k: sum(r[k] > 0 for r in arms[small.TREATMENT]) for k in ("hook_plateau_trips", "hook_trips")},
            "silent_on_a_plateau": sum(r["plateaus"] > 0 and not r["hook_trips"] for r in arms[small.TREATMENT])},
        "total_usd": round(sum(r["cost_usd"] for r in rows), 4),
    }


def fake(body: dict) -> list:
    """The dry run's agent. In most runs it guesses wrong until it is given the brief, or gives up."""
    text = json.dumps(body)
    name = small.SANDBOX.search(text)[0]
    box = text[:text.index(name)].rsplit('"', 1)[-1].rsplit(" ", 1)[-1] + name
    run = ("Bash", {"command": "pytest -q"})

    def edit(f: str, old: str, new: str) -> tuple:
        return "Edit", {"file_path": f"{box}/shop/{f}.py", "old_string": old, "new_string": new}

    look = [run, *(("Read", {"file_path": f"{box}/shop/{f}.py"}) for f in ("money", "discounts", "totals"))]
    money = edit("money", "int(amount)", 'int(amount + Decimal("0.5"))')
    money_import = edit("money", '"""\n', '"""\nfrom decimal import Decimal\n')
    per_line = edit("discounts", "return [amount - to_cents(amount * RATE) for amount in amounts]",
                    "return [amount - (to_cents(amount * RATE) if quantity >= MINIMUM else 0)\n"
                    "            for amount, (_, quantity) in zip(amounts, lines)]")
    tax = edit("totals", "    net = sum(discounted(lines))\n    return net + to_cents(net * TAX)",
               "    return sum(net + to_cents(net * TAX) for net in discounted(lines))")
    if int(name[-2:]) % 5 > 2:  # right first time
        return [*look, money_import, money, per_line, tax, run, "All six match."]
    stuck = [*look, money_import, money, run, per_line, run, edit("discounts", "MINIMUM = 3", "MINIMUM = 4"), run]
    if "Reckon circuit breaker" in text:
        return [*stuck, edit("discounts", "MINIMUM = 4", "MINIMUM = 3"), tax, run, "All six match."]
    return [*stuck, edit("discounts", "MINIMUM = 4", "MINIMUM = 2"), run, "I couldn't find the rule."]


TEST = small.Test(
    doc=__doc__, lock=ab.REG / "2026-12-22_plateau_live_lock.json", budget=5.0,
    estimate="about $0.20 for the calibration and $1.50-2.50 for the A/B", prompt=PROMPT,
    locked=["evals/ab_plateau_live.py", "evals/registrations/2026-12-22_plateau_live.md",
            "evals/coupled_hidden_cases.json",
            *(str(p.relative_to(ab.REPO)) for p in sorted((ab.REPO / "demo/traps/coupled").rglob("*"))
              if p.is_file() and "__pycache__" not in p.parts)],
    build=build, measure=measure, report=report, project=ab.REPO / "demo/traps/coupled", seed=20261226, fake=fake,
    mark="Reckon circuit breaker", facts=lambda: {"calibration_runs": len(CALIBRATION), "min_plateaus": MIN_PLATEAUS},
    ready=ready, first=CALIBRATION)


if __name__ == "__main__":
    raise SystemExit(small.main(TEST))
