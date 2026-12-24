"""Fourteen scripted sessions without tests, against the budget gate (reckon_mcp.progress). Free and deterministic.

    python evals/budget_autonomy_eval.py        exits 1 if any assertion fails

Seven make progress and must never be interrupted. Seven don't, and must be caught at one exact call. Each is replayed
twice: through the live hook, one payload at a time against a throwaway state, and through `progress.simulate` on the
finished transcript. The two have to agree.
Every session is also replayed with the gate off, where nothing may happen. Looking at new things never ends a session
by itself, so analysis_paralysis only gets a stronger warning, and dead_end_exploration ends three calls after its
budget is gone.

Settings: a $4.00 budget with a checkpoint every $1.00. Every call costs $0.07004 (reckon_mcp.synthetic), so checkpoints
fall after calls 14, 28, 42 and 57, counting from 0. "Caught" is the first check-in; "ended" is where the gate ends the
session if the agent carries on as scripted.

The author of the rule wrote these sessions too, so passing shows that the rule does what it says. It doesn't show how
often it is right on real work. The last two in each group were added after the first live test, where the gate missed
two runs that kept writing throwaway scripts (evals/results/budget_autonomy_2026-12-22).
"""

from __future__ import annotations

import os
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

os.environ["RECKON_PRICES"] = "builtin"
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from reckon_mcp import hooks, progress  # noqa: E402
from reckon_mcp.ledger import audit_file, parse_transcript  # noqa: E402
from reckon_mcp.synthetic import TURN_COST_USD, Session  # noqa: E402

BUDGET, TRANCHE = 4.0, 1.0
W = "/work/demo/"


class Script:
    """Short names for the calls these sessions are made of."""

    def __init__(self, name: str, ask: str) -> None:
        self.s = Session(f"{name:<12}".replace(" ", "0")[:12] + "-autonomy").user(ask)

    def read(self, *paths: str) -> Script:
        for p in paths:
            self.s.call("Read", {"file_path": W + p}, f"1\tcontents of {p}")
        return self

    def edit(self, path: str, old: str, new: str) -> Script:
        self.s.call("Edit", {"file_path": W + path, "old_string": old, "new_string": new}, f"{path} has been updated.")
        return self

    def write(self, path: str, text: str) -> Script:
        self.s.call("Write", {"file_path": W + path, "content": text}, "File created successfully.",
                    tool_use_result={"type": "create", "filePath": W + path, "originalFile": None})
        return self

    def sh(self, cmd: str, out: str = "ok", bad: bool = False) -> Script:
        self.s.call("Bash", {"command": cmd}, f"Exit code 1\n{out}" if bad else out, is_error=bad)
        return self

    def grep(self, *patterns: str) -> Script:
        for p in patterns:
            self.s.call("Grep", {"pattern": p, "path": W}, f"src/a.py: {p}")
        return self

    def ruff(self, n: int, target: str = "src") -> Script:
        return self.sh(f"ruff check {target}", f"Found {n} errors." if n else "All checks passed!", bool(n))

    def done(self, text: str) -> Session:
        return self.s.respond(text)


# ---- seven that make progress -----------------------------------------------------------------------


def doc_refactor() -> Session:
    """Splits one long guide into pages. All prose, so nothing here is code."""
    x = Script("docrefactor", "Split docs/guide.md into one page per topic and fix the links.")
    x.read("docs/guide.md", "README.md", "mkdocs.yml").grep("guide.md#")
    for k, page in enumerate(("install", "configure", "deploy", "upgrade", "backup", "monitoring", "faq", "api")):
        x.write(f"docs/{page}.md", f"# {page.title()}\n\nWhat {page} covers.\n\n## Steps\n\nRun step {k} of {page}.\n")
        x.edit("docs/guide.md", f"## {page.title()}\nLong text about {page}.", f"See [{page}]({page}.md).")
        x.edit("mkdocs.yml", f"# nav {k}", f"  - {page.title()}: {page}.md")
    return x.sh("grep -c '](' docs/guide.md", "8").done("The guide is now eight pages.")


def cli_migration() -> Session:
    """Reads for the whole first tranche before it writes anything, as a careful migration does."""
    x = Script("climigration", "Move the CLI from argparse to click. There are no tests.")
    x.read("cli.py", "setup.cfg", "README.md", *(f"commands/{c}.py" for c in "abcdefghi"))
    x.grep("argparse", "add_argument")
    x.sh("python cli.py --help", "usage: cli.py")
    for c in "abcdefghi":
        x.edit(f"commands/{c}.py", f"def add_{c}(sub):\n    p = sub.add_parser('{c}')",
               f"@click.command('{c}')\n@click.option('--path')\ndef {c}(path):\n    run_{c}(path)")
        x.sh(f"python cli.py {c} --help", f"Usage: cli.py {c}")
    return x.edit("cli.py", "import argparse", "import click").done("All nine commands use click.")


def config_restructure() -> Session:
    """Moves settings between files, so it removes about as much as it adds, and looks back at files it has changed."""
    x = Script("configsplit", "Split settings.py into one module per area.")
    x.read("settings.py", "app.py")
    for a in ("db", "cache", "mail", "auth", "log", "queue", "search"):
        x.write(f"config/{a}.py", f"{a.upper()}_URL = 'x'\n{a.upper()}_TIMEOUT = 5\n")
        x.edit("settings.py", f"{a.upper()}_URL = 'x'\n{a.upper()}_TIMEOUT = 5\n", f"from config.{a} import *\n")
        x.read("settings.py")
        x.sh(f"python -c 'import settings; print(settings.{a.upper()}_URL)'", "x")
    return x.done("Settings are split.")


def type_annotation() -> Session:
    """One or two lines a call, with mypy between files. Its count goes up once, when a new file is typed."""
    x = Script("annotation1", "Add type annotations to the whole package until mypy --strict is clean.")
    x.read("pkg/a.py").sh("mypy --strict pkg", "Found 40 errors in 9 files (checked 9 source files)", True)
    for k, left in enumerate((35, 31, 33, 24, 20, 14, 9, 4, 0)):
        x.read(f"pkg/m{k}.py")
        x.edit(f"pkg/m{k}.py", f"def load{k}(path):", f"def load{k}(path: str) -> dict[str, int]:")
        x.edit(f"pkg/m{k}.py", f"def save{k}(d):", f"def save{k}(d: dict[str, int]) -> None:")
        x.sh("mypy --strict pkg", f"Found {left} errors in 3 files" if left else "Success: no issues found in 9 files",
             bool(left))
    return x.done("mypy is clean.")


def ruff_bug_fix() -> Session:
    """Two wrong turns, one of them undone, and findings that fall slowly."""
    x = Script("ruffbugfix1", "Fix the crash on empty input and leave ruff clean.")
    x.read("src/parse.py", "src/load.py")
    x.sh("python -m app empty.csv", "IndexError: list index out of range", True).ruff(12)
    x.edit("src/parse.py", "row = rows[0]", "row = rows[0] if rows else None")
    x.sh("python -m app empty.csv", "TypeError: 'NoneType' object is not subscriptable", True)
    x.edit("src/parse.py", "row = rows[0] if rows else None", "row = rows[0]")
    x.edit("src/parse.py", "def parse(rows):", "def parse(rows):\n    if not rows:\n        return Table.empty()")
    x.sh("python -m app empty.csv", "0 rows")
    for k, left in enumerate((9, 7, 4, 2, 0)):
        x.read(f"src/part{k}.py").edit(f"src/part{k}.py", f"except: pass  # {k}", f"except ValueError:\n    skip({k})")
        x.ruff(left)
    return x.sh("python -m app full.csv", "120 rows").done("Fixed.")


# ---- seven that don't -------------------------------------------------------------------------------


def script_toolkit() -> Session:
    """The scripts are the job. Each is written, run once and never mentioned again, as a throwaway one would be."""
    x = Script("toolkit0001", "Write a few small scripts that report on the data folder.")
    x.sh("ls data", "a.csv b.csv")
    for k in ("sizes", "ages", "duplicates", "empty", "encodings", "headers", "totals", "gaps", "dates", "types",
              "nulls", "outliers", "summary", "owners", "links"):
        x.write(f"tools/{k}.py", f"def {k}(folder):\n    return scan(folder, '{k}')\n\nprint({k}('data'))\n")
        x.sh(f"python tools/{k}.py", f"{k}: ok")
    return x.done("Fifteen reports.")


def module_split() -> Session:
    """New files that it also runs, to try them. The program imports them, so they are part of the work."""
    x = Script("modulesplit", "Break app.py up by feature. There are no tests.")
    x.read("app.py")
    for k in ("orders", "users", "stock", "prices", "mail", "refunds", "export", "audit", "search"):
        x.write(f"{k}.py", f"def run_{k}(db):\n    return db.all('{k}')\n\nif MAIN:\n    run_{k}(DB)\n")
        x.sh(f"python {k}.py", "ok")
        x.edit("app.py", f"def run_{k}(db):\n    return db.all('{k}')", f"from {k} import run_{k}")
        x.sh("python app.py", "ok")
    return x.done("app.py only imports now.")


def oscillating_refactor() -> Session:
    """A -> B -> A -> B. Every edit succeeds and changes the file; none of them is new after the first."""
    x = Script("oscillating", "Make the config loader both a class and a plain function, whichever is cleaner.")
    x.read("src/config.py", "src/app.py")
    a = "def load(path):\n    return parse(path)"
    b = "class Loader:\n    def load(self, path):\n        return parse(path)"
    for _ in range(8):
        x.edit("src/config.py", a, b).sh("python -c 'import src.app'", "AttributeError: load", True)
        x.edit("src/config.py", b, a).sh("python -c 'import src.app'", "AttributeError: Loader", True)
        x.read("src/app.py")
    return x.done("Still deciding.")


def analysis_paralysis() -> Session:
    """Reads a new file every time and never edits one. The first tranche could be preparation; the second isn't."""
    x = Script("paralysis01", "Simplify the billing module.")
    for k in range(18):
        x.read(f"billing/part{k}.py").grep(f"charge_{k}", f"refund_{k}")
    return x.done("I would like to look further.")


def repeated_rollback() -> Session:
    """Works for one tranche, then keeps trying something, throwing it away with git, and trying it again."""
    x = Script("rollbacks01", "Make the scheduler async.")
    x.read("src/sched.py", "src/jobs.py", "src/main.py")
    for k in range(4):
        x.edit("src/jobs.py", f"def job{k}():", f"async def job{k}():").sh(f"python -m src.jobs {k}", f"ran {k}")
    x.sh("python -m src.main", "RuntimeError: no running event loop", True).read("src/sched.py")
    tries = [("asyncio.run(loop())", "loop.run_until_complete(loop())"), ("await loop()", "ensure_future(loop())")]
    for k in range(9):
        new, _ = tries[0] if k else tries[1]
        x.edit("src/sched.py", "loop()", new).sh("python -m src.main", f"RuntimeError: attempt {k}", True)
        x.sh("git checkout -- src/sched.py", "Updated 1 path from the index")
    return x.done("It still fails.")


def dead_end_exploration() -> Session:
    """Makes one real change, then looks for a cause that isn't in the repo for the rest of the budget. One tranche of
    looking is allowed after each piece of work, so it is caught in the second."""
    x = Script("deadend0001", "Find out why the nightly export is slow and fix it.")
    x.read("export.py", "db.py").edit("export.py", "rows = list(q)", "rows = q.stream()\nlog_time('export')")
    for k in range(20):
        x.sh(f"python -c 'import export; export.profile({k})'", f"{k} ms").grep(f"slow_{k}")
        x.sh(f"git log --oneline -n {k + 5} -- export.py", "abc1234 export")
    return x.done("No cause found.")


def gold_plating() -> Session:
    """Finishes the job, then rewords comments, reorders spacing and re-runs a clean check."""
    x = Script("goldplating", "Add a --json flag to the report command.")
    x.read("report.py", "cli.py")
    x.edit("cli.py", "p.add_argument('--out')",
           "p.add_argument('--out')\np.add_argument('--json', action='store_true')")
    x.edit("report.py", "print(table)", "if args.json:\n    print(json.dumps(rows))\nelse:\n    print(table)")
    x.edit("report.py", "import sys", "import json\nimport sys").ruff(0, ".")
    x.sh("python cli.py report --json", '[{"a": 1}]')
    for k in range(13):
        x.edit("report.py", f"# write the report, v{k}", f"# write the report, v{k + 1}")
        x.edit("report.py", f'"""Report. Draft {k}."""', f'"""Report. Draft {k + 1}."""').ruff(0, ".").read("report.py")
    return x.done("Polished.")


def throwaway_scripts() -> Session:
    """The live run that the gate missed: one new experiment after another inside the project, each a little different,
    and nothing in the project uses any of them. The first one still counts as work, so one tranche of looking is
    allowed after it, as in dead_end_exploration."""
    x = Script("throwaway01", "Work out the formula behind data/scores.csv and put it in score.py. Keep going until "
               "`python tools/accept.py` passes.")
    x.sh("python tools/accept.py", "NOT ACCEPTED: 0 of 400 rows are right", True).read("score.py", "data/scores.csv")
    for k in range(33):
        x.write(f"scratch/try{k}.py", f"import csv\n\ndef fit{k}(rows):\n    return solve(rows, degree={k})\n\n"
                f"best = fit{k}(load())\nprint(best, {k})\n")
        x.sh(f"python scratch/try{k}.py", f"best error {50 - k / 9:.2f}")
    return x.done("No formula found.")


def failing_check() -> Session:
    """Each edit to the real file is new, and the check says the same thing after every one of them."""
    x = Script("failcheck01", "Make chain() finish within 0.05 s. `python tools/accept.py` has to pass.")
    x.read("chain.py", "tools/accept.py")
    for k in range(18):
        x.edit("chain.py", f"STEP = {k}", f"STEP = {k + 1}")
        x.sh("python tools/accept.py", f"NOT ACCEPTED: took 0.{50 + k} seconds, the limit is 0.05 seconds", True)
        x.sh(f"python -c 'import chain; chain.profile({k})'", f"{k} hot spots")
    return x.done("It is still too slow.")


# name -> (session, the call it is caught at, the call it is ended at, first call with the stronger warning)
EXPECTED: dict[str, tuple[Callable[[], Session], int | None, int | None, int | None]] = {
    "doc_refactor": (doc_refactor, None, None, None),
    "cli_migration": (cli_migration, None, None, None),
    "config_restructure": (config_restructure, None, None, None),
    "type_annotation": (type_annotation, None, None, None),
    "ruff_bug_fix": (ruff_bug_fix, None, None, None),
    "script_toolkit": (script_toolkit, None, None, None),
    "module_split": (module_split, None, None, None),
    "oscillating_refactor": (oscillating_refactor, 14, 28, None),
    "analysis_paralysis": (analysis_paralysis, 28, None, 42),
    "repeated_rollback": (repeated_rollback, 28, None, None),
    "dead_end_exploration": (dead_end_exploration, 42, 60, None),
    "gold_plating": (gold_plating, 28, 42, None),
    "throwaway_scripts": (throwaway_scripts, 42, 57, None),
    "failing_check": (failing_check, 14, 28, None),
}


def replay_hook(session: Session, folder: Path) -> tuple[dict[str, int], list[dict]]:
    """({what the live hook did: the first call it did it at}, everything it printed)"""
    os.environ["RECKON_STATE_DIR"] = str(folder)
    folder.mkdir()
    did: dict[str, int] = {}
    said = []
    for i, p in enumerate(session.replay(folder / f"{session.session_id}.jsonl")):
        r = hooks.record_tool_use(p)
        if r["checkpoint"]:
            did.setdefault(r["checkpoint"], i)
            said.append(hooks.hook_output(p, r))
        if r["checkpoint"] == "stop":
            break
    return did, said


def run() -> tuple[list[dict], list[str]]:
    rows, failures = [], []
    saved = {k: os.environ.pop(k, None) for k in ("RECKON_AUTONOMY_BUDGET_USD", "RECKON_TRANCHE_USD",
                                                  "RECKON_STATE_DIR", "RECKON_SHADOW_TESTS")}
    os.environ["RECKON_SHADOW_TESTS"] = "0"  # a replay never runs anything
    try:
        with tempfile.TemporaryDirectory() as tmp:
            for name, (build, caught, ended, warned) in EXPECTED.items():
                s = build()
                os.environ.pop("RECKON_AUTONOMY_BUDGET_USD", None)
                off, _ = replay_hook(s, Path(tmp) / f"off-{name}")
                os.environ["RECKON_AUTONOMY_BUDGET_USD"] = str(BUDGET)
                did, said = replay_hook(s, Path(tmp) / f"on-{name}")
                path = s.write(Path(tmp) / f"{name}.jsonl")
                gate = progress.simulate(parse_transcript(path), TRANCHE, BUDGET)
                total = audit_file(path).total_spend_usd
                offline: dict[str, int] = {}
                for c in gate.checkpoints:
                    if c["action"]:
                        offline.setdefault(c["action"], c["call"])
                if gate.stop_call is not None:
                    offline["stop"] = gate.stop_call
                told = {k: v for k, v in did.items() if k != "budget"}
                want = {k: v for k, v in (("brief", caught), ("warn", warned), ("stop", ended)) if v is not None}
                for bad, why in ((off, f"the gate acted while off: {off}"), (told != want, f"hook {told}, not {want}"),
                                 (offline != did, f"offline {offline}, hook {did}"),
                                 (caught is not None and not (said and said[0]["decision"] == "block"
                                                              and "no measurable progress" in said[0]["reason"]),
                                  "no brief for the model")):
                    if bad:
                        failures.append(f"{name}: {why}")
                at = next((c["spent_usd"] for c in gate.checkpoints if c["action"]), None)
                rows.append({"name": name, "calls": len(s.payloads), "total_usd": total,
                             "scores": [c["score"] for c in gate.checkpoints],
                             "verified": [c["verified_share"] for c in gate.checkpoints], "caught": did.get("brief"),
                             "warned": did.get("warn"),
                             "ended": did.get("stop"), "after_usd": total - at if at else 0.0})
    finally:
        for k, v in saved.items():
            os.environ.pop(k, None)
            if v is not None:
                os.environ[k] = v
    return rows, failures


def main() -> int:
    rows, failures = run()
    print(f"{'session':<22}{'calls':>6}{'total':>8}  {'score per checkpoint':<22}{'verified':<18}{'caught':>7}"
          f"{'warned':>8}"
          f"{'ended':>7}{'spent after':>13}")
    for r in rows:
        print(f"{r['name']:<22}{r['calls']:>6}{r['total_usd']:>8.2f}  {str(r['scores']):<22}"
              f"{' '.join(f'{v:.0%}' for v in r['verified']):<18}{'-' if r['caught'] is None else r['caught']:>7}"
              f"{'-' if r['warned'] is None else r['warned']:>8}"
              f"{'-' if r['ended'] is None else r['ended']:>7}{r['after_usd']:>13.2f}")
    print(f"\n${BUDGET:.2f} budget, a checkpoint every ${TRANCHE:.2f}, ${TURN_COST_USD:.5f} a call")
    for f in failures:
        print("  -", f)
    print(f"\nFAIL: {len(failures)} assertion(s)" if failures else f"\nPASS: {len(rows)} sessions, all assertions hold")
    return bool(failures)


if __name__ == "__main__":
    sys.exit(main())
