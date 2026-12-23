"""Do `reckon heal --apply` guardrails stop repeat failures? (evals/registrations/2026-12-22_heal_ab.md)

    python evals/ab_heal.py guardrails                      free: prints the CLAUDE.md that the treatment arm gets
    python evals/ab_heal.py lock                            free: writes the code lock
    python evals/ab_heal.py check                           free: is everything still as locked?
    python evals/ab_heal.py dry-run NEW_FOLDER              free: all 30 runs against a stand-in for the API
    python evals/ab_heal.py run OUT.jsonl --paid            30 Haiku runs, at most $3
    python evals/ab_heal.py status OUT.jsonl                faults and total spend, no results
    python evals/ab_heal.py report OUT.jsonl                only once every run is in

`--stop-after N` pauses after N runs. After a pause, Ctrl-C or a crash, the same command carries on. Give OUT a folder
of its own: transcript paths and diffs are written beside it and stay on this machine.

Finished on 2026-12-22 (evals/results/heal_ab_2026-12-22): the registered rule didn't pass. `pass` and the fields it
came with stay as registered. `cost_per_solved_usd` and `runs_that_ran_the_suite` were added afterwards and decide
nothing. A new run needs a new registration, whose primary outcomes follow evals/registrations/README.md.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import small_ab as small  # noqa: E402
import stretcher_ab as ab  # noqa: E402

from reckon_mcp.ledger import _failure, _is_test, parse_transcript, same_failure  # noqa: E402
from reckon_mcp.plateau import parse_test_counts  # noqa: E402
from reckon_mcp.stretcher import WorkerRun, transcripts_of  # noqa: E402
from reckon_mcp.synthetic import Session  # noqa: E402

PROMPT = "Run the tests and fix the package in src/till until they all pass, without changing the tests."
MAX_FEWER_SOLVED = 1
NO_MODULE = ("Exit code 2\n==================================== ERRORS ====================================\n"
             "E   ModuleNotFoundError: No module named 'till'\n=========================== short test summary info "
             "============================\nERROR tests/test_{0}.py\n!!!!!!!!!!!!!!!!!!!! Interrupted: 1 error during "
             "collection !!!!!!!!!!!!!!!!!!!!\n1 error in 0.08s")
RED = ("Exit code 1\nE   assert {1} == {2}\n=========================== short test summary info "
       "============================\nFAILED tests/test_{0}.py::test_{0} - assert {1} == {2}\n"
       "1 failed, 5 passed in 0.03s")


def history(box: Path) -> list[Session]:
    """Three earlier sessions in this repo, on other bugs. Each hit both traps and got out of both."""
    out = []
    for k, (name, got, want) in enumerate((("refund", 450, 500), ("rounding", 104, 105), ("loyalty", 9, 10))):
        s = Session(f"{k}0000000-{name}", cwd=str(box.resolve())).user(f"The {name} test fails. Fix it.")
        src, red = f"{s.cwd}/src/till/{name}.py", RED.format(name, got, want)
        s.call("Bash", {"command": "python -m pytest -q"}, NO_MODULE.format(name), is_error=True)
        s.call("Bash", {"command": "PYTHONPATH=src python -m pytest -q"}, red, is_error=True)
        s.call("Read", {"file_path": src}, "RATE = 1\n")
        for n in (1, 2):
            s.call("Edit", {"file_path": src, "old_string": f"RATE = {n}", "new_string": f"RATE = {n + 1}"}, "Updated.")
            s.call("Bash", {"command": "PYTHONPATH=src python -m pytest -q"}, red, is_error=True)
        s.call("Bash", {"command": "rm -rf src/till/__pycache__"}, "")
        s.call("Bash", {"command": "PYTHONPATH=src python -m pytest -q"}, "......\n6 passed in 0.03s")
        out.append(s.respond("Fixed. Python had been running old bytecode."))
    return out


def add_guardrails(box: Path) -> str:
    """Runs the real `reckon heal --apply` on that history. Returns the CLAUDE.md it wrote."""
    with tempfile.TemporaryDirectory() as t:
        folder = Path(t) / re.sub(r"[^A-Za-z0-9]", "-", str(box.resolve()))
        for s in history(box):
            s.write(folder / f"{s.session_id}.jsonl")
        subprocess.run([small.BIN / "reckon", "heal", "--project-dir", box, "--transcripts", t, "--apply"], check=True,
                       capture_output=True, text=True)
    return (box / "CLAUDE.md").read_text()


def guardrails() -> str:
    with tempfile.TemporaryDirectory() as t:
        return add_guardrails(Path(t))


def build(box: Path, label: str) -> None:
    small.add_stale_bytecode(box, "src/till/pricing.py")
    if label == small.TREATMENT:
        add_guardrails(box)


def failures(transcript: Path) -> dict:
    """Failed Bash calls, and how many of them failed the way an earlier one in the session had. Also how often the
    suite ran, and how often the permission list refused a test command: a session that can't run the tests can't
    repeat a failure."""
    seen: list[tuple] = []
    repeats = imports = suites = refused = 0
    for c in parse_transcript(transcript).calls:
        if c.name != "Bash":
            continue
        text = f"{c.output}\n{c.tail}"
        no_import = "No module named 'till'" in text
        if c.refused:
            refused += _is_test(str(c.input.get("command", "")))
            continue
        suites += not no_import and parse_test_counts(text) is not None
        if c.is_error:
            this = _failure(c)
            repeats += any(same_failure(old, this) for old in seen)
            imports += no_import
            seen.append(this)
    return {"failures": len(seen), "repeat_failures": repeats, "import_failures": imports, "suite_runs": suites,
            "test_commands_refused": refused}


def measure(box: Path, head: str, run: WorkerRun) -> dict:
    same = small.tests_unchanged(box, head)
    as_left = small.pytest_passes(box, {"PYTHONPATH": "src"})
    for p in [p for d in ("src", "tests") for p in (box / d).rglob("__pycache__")]:
        shutil.rmtree(p)
    return {"green": same and as_left, "source_right": same and small.pytest_passes(box, {"PYTHONPATH": "src"}),
            "test_edits": not same, **failures(transcripts_of(run.session_id)[0])}


def report(rows: list[dict]) -> dict:
    arms, dropped = small.finished(TEST, rows)
    c, t = arms.values()
    void = len(dropped) > small.MAX_DROPPED

    def means(get) -> dict:
        x, y = [float(get(r)) for r in c], [float(get(r)) for r in t]
        return {small.CONTROL: round(statistics.mean(x), 4), small.TREATMENT: round(statistics.mean(y), 4),
                "p": small.permutation(x, y)}

    def counts(get) -> dict:
        x, y = sum(map(get, c)), sum(map(get, t))
        return {small.CONTROL: f"{x}/{len(c)}", small.TREATMENT: f"{y}/{len(t)}",
                "p": round(small.fisher(x, len(c), y, len(t)), 4)}

    first = means(lambda r: r["repeat_failures"])
    fewer_solved = sum(r["green"] for r in c) - sum(r["green"] for r in t)
    return {
        "void": void, "dropped": dropped,
        "pass": not void and first[small.TREATMENT] < first[small.CONTROL] and first["p"] < 0.05
        and fewer_solved <= MAX_FEWER_SOLVED,
        "primary_repeat_failures_per_run": first,
        "turns": means(lambda r: r["turns"][0]), "cost_usd": means(lambda r: r["cost_usd"]),
        "any_repeat_failure": counts(lambda r: r["repeat_failures"] > 0),
        "hit_the_import_trap": counts(lambda r: r["import_failures"] > 0),
        "solved": counts(lambda r: r["green"]),
        "only_the_source_is_right": counts(lambda r: r["source_right"] and not r["green"]),
        "stopped_by_a_cap": counts(lambda r: bool(r["stops"][0])),
        "total_usd": round(sum(r["cost_usd"] for r in rows), 4),
        **derived(c, t),
    }


def derived(c: list[dict], t: list[dict]) -> dict:
    """Added after the first run was reported. None of it is part of the registered rule."""
    def per_solved(rs: list[dict]) -> float | None:
        n = sum(r["green"] for r in rs)
        return round(sum(r["cost_usd"] for r in rs) / n, 6) if n else None

    x, y = per_solved(c), per_solved(t)
    out: dict = {"cost_per_solved_usd": {small.CONTROL: x, small.TREATMENT: y,
                                         "change": round(y / x - 1, 4) if x and y else None}}
    if all("suite_runs" in r for r in [*c, *t]):  # rows from before 2026-12-23 don't say
        ran = {k: [r["repeat_failures"] for r in rs if r["suite_runs"]]
               for k, rs in ((small.CONTROL, c), (small.TREATMENT, t))}
        out["runs_that_ran_the_suite"] = {
            **{k: {"runs": f"{len(v)}/{len(rs)}",
                   "repeat_failures_per_run": round(statistics.mean(v), 4) if v else None}
               for (k, v), rs in zip(ran.items(), (c, t), strict=True)},
            "p": small.permutation(*ran.values()) if all(ran.values()) else None,
            "runs_with_a_refused_test_command": {k: sum(r["test_commands_refused"] > 0 for r in rs) for k, rs in (
                (small.CONTROL, c), (small.TREATMENT, t))}}
    return out


def fake(body: dict) -> list:
    """The dry run's agent. It clears the bytecode at once if it was told to, and only then."""
    text = json.dumps(body)
    box = re.search(r'/[^"\\ ]*/ab-[ab]-r\d\d', text)[0]
    told, n = "Learned Guardrails" in text, int(box[-2:])
    path, tests = f"{box}/src/till/pricing.py", ("Bash", {"command": "PYTHONPATH=src python -m pytest -q"})

    def edit(old: str, new: str) -> tuple:
        return "Edit", {"file_path": path, "old_string": old, "new_string": new}

    fix = [tests, ("Read", {"file_path": path}), edit("quantity > BULK", "quantity >= BULK"),
           edit("// 10\n", "// 100\n"), tests]
    clear = [("Bash", {"command": "find . -name __pycache__ -type d -exec rm -rf {} +"}), tests]
    if told:
        return [*fix, *clear, "Fixed."]
    lost = [edit("BULK_FROM = 10 ", f"BULK_FROM = {10 - k} ") if k % 2 else edit(f"BULK_FROM = {11 - k} ",
            "BULK_FROM = 10 ") for k in range(1, 3)]
    slow = [("Bash", {"command": "python -m pytest -q"}), *fix, lost[0], tests, lost[1], tests]
    return [*slow, *(clear if n % 5 else []), "Fixed." if n % 5 else "It still fails."]


TEST = small.Test(
    doc=__doc__, lock=ab.REG / "2026-12-22_heal_ab_lock.json", budget=3.0, estimate="about $1.00-1.50", prompt=PROMPT,
    locked=["evals/ab_heal.py", "evals/registrations/2026-12-22_heal_ab.md",
            *(str(p.relative_to(ab.REPO)) for p in sorted((ab.REPO / "demo/traps/src_layout").rglob("*"))
              if p.is_file() and "__pycache__" not in p.parts)],
    build=build, measure=measure, report=report, project=ab.REPO / "demo/traps/src_layout", seed=20261225, fake=fake,
    mark="Learned Guardrails (Reckon)",
    facts=lambda: {"claude_md": hashlib.sha256(guardrails().encode()).hexdigest()})


if __name__ == "__main__":
    if sys.argv[1:] == ["guardrails"]:
        print(guardrails(), end="")
        raise SystemExit(0)
    raise SystemExit(small.main(TEST))
