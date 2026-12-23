"""`reckon heal`: learn this repo's recurring agent traps from past sessions, and write them into CLAUDE.md.

    reckon heal [--project-dir .] [--all] [--apply] [--transcripts DIR]

It reads Claude Code's own transcripts (~/.claude/projects/**/*.jsonl) for the sessions that ran in
this repo (or every repo, with --all), runs each through the ledger, and pools what kept costing
time and money across sessions:

  - loops: identical failures retried, patching plateaus, unchanged files re-read, edits rolled back,
    each with what finally fixed it when that is visible (e.g. deleting stale __pycache__)
  - commands that don't exist here (`python: command not found`) and what worked instead
  - test runners that can't import (`No module named pytest`) and the runner, or the PYTHONPATH, that did work
  - commands Claude Code refused because it can't check them (`( ... )` groups)
  - full test suites that take a minute or more, run again and again while working

It prints the top three sinks in plain English, then a `## Learned Guardrails (Reckon)` block for
CLAUDE.md: short, deterministic rules with the evidence behind each. Without --apply it only previews.
With --apply it writes the block between markers; a second run with the same history changes nothing,
and text outside the markers is never touched. Everything stays on this machine. The MCP server offers the
same thing as `heal_guardrails`, which shows the exact diff in a form and writes it only if you approve.
"""
from __future__ import annotations

import argparse
import difflib
import glob
import os
import re
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from . import __version__
from .ledger import _SELECTS_TESTS, LedgerReport, _is_test, _runs_tests, audit_file

HEADING = "## Learned Guardrails (Reckon)"
BEGIN = "<!-- reckon:guardrails:begin (written by `reckon heal`; edits between these markers are replaced) -->"
END = "<!-- reckon:guardrails:end -->"
_BEGIN_MARK = "<!-- reckon:guardrails:begin"
# our block: heading, begin marker, then anything that is not another begin marker, then the end marker
_BLOCK = re.compile(re.escape(HEADING) + r"\s*\n\s*" + re.escape(_BEGIN_MARK) + r"(?:(?!" + re.escape(_BEGIN_MARK)
                    + r").)*?" + re.escape(END) + r"\n?", re.S)


class MarkerError(ValueError):
    """CLAUDE.md has reckon markers that don't pair up: writing could eat text, so we refuse."""

_NOT_FOUND = (re.compile(r"command not found: ([A-Za-z][\w.+-]+)"),        # zsh
              re.compile(r"(?:^|\s)([A-Za-z][\w.+-]+): command not found"))  # bash
_NO_MODULE = re.compile(r"No module named '?([\w.]+)'?")
_GROUP_REFUSED = re.compile(r"can't be checked before it runs", re.I)
_EPHEMERAL = re.compile(r"\$\{?\w|/tmp/|/private/|/var/folders/|scratchpad")
_STALE_FIX = re.compile(r"__pycache__|\.pyc\b|PYTHONDONTWRITEBYTECODE|-B\b")

SLOW_SUITE_S = 60  # the runner's own reported time, not wall time: a wait for permission isn't a slow suite
SLOW_SUITE_RUNS = 3


@dataclass
class Friction:
    key: tuple
    kind: str
    subject: str
    count: int = 0  # occurrences: loops, or failing calls
    calls: int = 0  # tool calls involved
    usd: float = 0.0
    minutes: float = 0.0
    sessions: set = field(default_factory=set)
    alternatives: dict = field(default_factory=lambda: defaultdict(int))  # what worked instead / fixed it

    @property
    def best_alternative(self) -> str | None:
        return max(sorted(self.alternatives), key=lambda a: self.alternatives[a]) if self.alternatives else None

    def score(self) -> tuple:
        return (round(self.usd, 4), self.count, self.calls, self.subject)


def _project_transcripts(root: Path, project: Path | None) -> list[str]:
    files = [f for f in glob.glob(str(root / "**" / "*.jsonl"), recursive=True) if "/subagents/" not in f]
    if project is None:
        return sorted(files)
    prefix = re.sub(r"[^A-Za-z0-9]", "-", str(project))
    return sorted(f for f in files if Path(f).parent.name.startswith(prefix))


def _in_project(report_cwd: str | None, project: Path | None) -> bool:
    if project is None:
        return True
    if not report_cwd:
        return False
    cwd = os.path.realpath(report_cwd)
    return cwd == str(project) or cwd.startswith(str(project) + os.sep)


def _minutes(calls) -> float:
    ts = [c.timestamp for c in calls if c.timestamp]
    return (max(ts) - min(ts)).total_seconds() / 60 if len(ts) > 1 else 0.0


def _rel(signature: str, project: Path | None) -> str:
    """Each path of a (comma-separated) signature, relative to the project when it is inside it."""
    if not project:
        return signature
    out = []
    for path in signature.split(", "):
        real = os.path.realpath(path) if path.startswith("/") else path  # /tmp vs /private/tmp
        out.append(real[len(str(project)) + 1:] if real.startswith(str(project) + os.sep) else path)
    return ", ".join(out)


def mine(reports: list[tuple[str, LedgerReport]], project: Path | None) -> list[Friction]:
    items: dict[tuple, Friction] = {}

    def get(key: tuple, kind: str, subject: str) -> Friction:
        return items.setdefault(key, Friction(key=key, kind=kind, subject=subject))

    for sid, r in reports:
        calls = r.calls
        for lp in r.loops:
            subject = lp.signature if lp.kind in ("bash_retry",) else _rel(lp.signature, project)
            f = get(("loop", lp.kind, subject), lp.kind, subject)
            f.count += 1
            f.calls += len(lp.call_indices)
            f.usd += lp.waste_usd
            f.minutes += _minutes([calls[i] for i in lp.call_indices])
            f.sessions.add(sid)
            # what ended it: the first successful Bash after the loop that a test run then confirmed
            after = [c for c in calls[lp.call_indices[-1] + 1:] if c.name == "Bash" and c.has_result][:6]
            fix = next((c for c in after if not c.is_error and _STALE_FIX.search(str(c.input.get("command", "")))),
                       None)
            if fix is not None and lp.kind in ("bash_retry", "patching_plateau") and \
                    (lp.kind == "patching_plateau" or _is_test(lp.signature)):
                f.alternatives["stale_bytecode"] += 1
        for c in calls:
            if c.name != "Bash" or not c.has_result:
                continue
            cmd = str(c.input.get("command", ""))
            text = f"{c.output}\n{c.tail}"
            if c.is_error and c.refused and _GROUP_REFUSED.search(text):
                f = get(("refused_group",), "refused_group", "( ... ) command groups")
                f.count += 1
                f.calls += 1
                f.usd += c.cost_usd
                f.sessions.add(sid)
                continue
            m = _NOT_FOUND[0].search(text) or _NOT_FOUND[1].search(text)
            if m and not c.refused:
                exe = m.group(1)
                f = get(("not_found", exe), "not_found", exe)
                f.count += 1
                f.calls += 1
                f.usd += c.cost_usd
                f.sessions.add(sid)
                for d in calls[c.index + 1:c.index + 8]:
                    dcmd = str(d.input.get("command", "")) if d.name == "Bash" else ""
                    alt = re.search(rf"(?:^|[\s;&|(])((?:\S*/)?{re.escape(exe)}3|\S*\.venv/bin/{re.escape(exe)})\b",
                                    dcmd)
                    if alt and not d.is_error:
                        f.alternatives[alt.group(1)] += 1
                        break
                continue
            m = _NO_MODULE.search(text)
            mod = m.group(1) if m else ""
            # `python -m flake8` with no flake8 is a missing tool, not a test runner that can't import
            tool = mod not in ("pytest", "unittest") and re.search(rf"-m\s+{re.escape(mod)}\b", cmd)
            if m and c.is_error and not c.refused and not tool and re.search(r"pytest|unittest|-m\s", cmd):
                f = get(("no_module", mod), "no_module", mod)
                f.count += 1
                f.calls += 1
                f.usd += c.cost_usd
                f.sessions.add(sid)
                ok = next((d for d in calls[c.index + 1:c.index + 10] if d.name == "Bash" and d.test_counts
                           and _runs_tests(str(d.input.get("command", "")))), None)
                if ok is not None:
                    worked = str(ok.input.get("command", ""))
                    runner = _test_part(worked)
                    path = _import_path(worked, project)
                    if runner and path and path != _import_path(cmd, project):
                        runner = f"PYTHONPATH={path} {runner}"  # the same runner, told where the code is
                    # the same runner working again means one test needed the module, not that the runner is wrong
                    if runner and runner != _test_part(cmd) and not _EPHEMERAL.search(runner):
                        f.alternatives[runner] += 1
                continue
            if c.test_seconds and c.test_seconds >= SLOW_SUITE_S and (suite := full_suite(cmd)):
                f = get(("slow_suite", suite), "slow_suite", suite)
                f.count += 1
                f.calls += 1
                f.usd += c.cost_usd
                f.minutes += c.test_seconds / 60
                f.sessions.add(sid)
    # recurring only: any loop counts; an error pattern must recur across sessions
    keep = [f for f in items.values() if f.kind in ("bash_retry", "patching_plateau", "repeated_read",
                                                     "edit_rollback")
            or (f.count >= SLOW_SUITE_RUNS if f.kind == "slow_suite" else len(f.sessions) >= 2)]
    return sorted(keep, key=lambda f: f.score(), reverse=True)


_PYTHONPATH = re.compile(r"(?:^|[\s;&(])PYTHONPATH=(\"[^\"]*\"|'[^']*'|[^\s;&|]+)")


def _import_path(cmd: str, project: Path | None) -> str:
    """The PYTHONPATH a command sets, relative to the project. Empty when it sets none, or one that holds only for
    that run: a variable, a temporary folder, or anywhere else outside the project."""
    m = _PYTHONPATH.search(cmd)
    if not m:
        return ""
    parts = [_rel(re.sub(r"^\$(?:PWD|\{PWD\}|\(pwd\))/|^\./", "", x), project)
             for x in m.group(1).strip("\"'").split(":") if x and x != "$PYTHONPATH"]
    path = ":".join(x.rstrip("/") or x for x in parts)
    return "" if not path or path.startswith(("/", "~")) or re.search(r"[$\s`]|:[/~]", path) else path


def _test_part(cmd: str) -> str:
    """The test-runner segment of a command line, without `cd …&&`, env assignments or pipes."""
    for part in re.split(r"&&|;|\|\|", cmd.split("|")[0] if "||" not in cmd else cmd):
        part = part.strip()
        if _is_test(part) and not re.match(r"cd\s", part):  # `cd ~/pytest-plugin` is not the runner
            words = [w for w in part.split() if not re.match(r"^[A-Z_][A-Z0-9_]*=|^\d?>&?\d?$|^2>&1$", w)]
            # the runner, not one run's args: a script runner (`tests/runtests.py`, `bin/test`) is the runner
            # itself, and what follows it (Django labels like `queries.test_x`) belongs to one run
            for k, w in enumerate(words):
                if re.search(r"(?:^|/)(?:runtests\.py|bin/test)$", w):
                    words = words[:k + 1]
                    break
            else:
                words = [w for w in words if not re.search(r"\.py\b|::|^tests?/|^-[qvsx]+$", w)]
            return " ".join(words)[:80]
    return ""


_VALUE_FLAG = re.compile(r"^(?:-[ncpoWr]|--(?:maxfail|tb|cov|durations|parallel|verbosity|settings|color|timeout"
                         r"|rootdir|basetemp|junitxml|cov-report))$")


def full_suite(cmd: str) -> str:
    """The runner, if this command runs a whole test suite: no file, directory, label or name picks a part of it."""
    if not _runs_tests(cmd) or _SELECTS_TESTS.search(cmd):
        return ""
    runner = _test_part(cmd)
    if not runner or _EPHEMERAL.search(runner):
        return ""
    seg = next((x for x in re.split(r"&&|;|\||\n", cmd) if _is_test(x) and not re.match(r"\s*cd\s", x)), "")
    words = [w for w in seg.split() if not re.match(r"^[A-Z_][A-Z0-9_]*=|^\d?>&?\S*$", w)]
    at = next((k for k, w in enumerate(words) if re.search(r"(?:^|/)(?:pytest|py\.test|runtests\.py|test|unittest|jest"
                                                           r"|vitest|rspec|tox|nox)$", w)), None)
    if at is None:
        return ""
    rest, skip = [], False
    for w in words[at + 1:]:
        if not skip and not w.startswith("-") and w.strip("./") not in ("", "test", "tests"):
            rest.append(w)
        skip = bool(_VALUE_FLAG.match(w))
    return "" if rest else re.sub(r"(?:\s+-\S+)+$", "", runner)


def _sessions(f: Friction) -> str:
    n = len(f.sessions)
    return f"{n} session{'s' if n != 1 else ''}"


def diagnose(f: Friction) -> str:
    cost = f" (${f.usd:.2f}" + (f", ~{f.minutes:.0f} min" if f.minutes >= 1 else "") + ")"
    if f.kind == "bash_retry":
        k = f.alternatives.get("stale_bytecode", 0)
        why = (f" {'Every time' if k == f.count else f'In {k} of them'}, deleting stale bytecode in `__pycache__` "
               "ended it.") if k else ""
        return (f"Claude stalled {f.count} time{'s' if f.count != 1 else ''} on `{f.subject}`, re-running it after "
                f"the same failure ({f.calls} runs, {_sessions(f)}){cost}.{why}")
    if f.kind == "patching_plateau":
        return (f"Claude patched `{f.subject}` over and over without the passing-test count moving "
                f"({f.count} plateau{'s' if f.count != 1 else ''}, {_sessions(f)}){cost}.")
    if f.kind == "repeated_read":
        return f"`{f.subject}` was re-read unchanged {f.calls} times ({_sessions(f)}){cost}."
    if f.kind == "edit_rollback":
        return f"Repeated edit-rollbacks on `{f.subject}` ({f.count}×, {_sessions(f)}){cost}."
    if f.kind == "not_found":
        alt = f.best_alternative
        return (f"`{f.subject}` isn't installed here: {f.count} commands failed with \"command not found\" "
                f"({_sessions(f)}){cost}." + (f" `{alt}` worked." if alt else ""))
    if f.kind == "no_module":
        return f"Tests failed to start with `No module named {f.subject}` {f.count} times ({_sessions(f)}){cost}."
    if f.kind == "slow_suite":
        return (f"The full suite (`{f.subject}`) ran {f.count} times at ~{f.minutes / f.count:.1f} min each "
                f"({_sessions(f)}){cost}.")
    if f.kind == "refused_group":
        return (f"{f.count} Bash commands were refused because they grouped commands in `( … )`, which Claude "
                f"Code can't check before running ({_sessions(f)}){cost}.")
    return f"{f.subject}: {f.count}×{cost}."


def rule(f: Friction) -> str:
    ev = f"(reckon: {f.count}× in {_sessions(f)})"
    if f.kind == "bash_retry":
        if f.alternatives.get("stale_bytecode"):
            return (f"If `{f.subject}` keeps failing the same way after an edit, check `__pycache__` for stale "
                    f"bytecode before editing again; deleting it fixed this before. {ev}")
        if _is_test(f.subject):
            return (f"If `{f.subject}` fails twice with the same error, stop: read the failing test and check the "
                    f"environment (`which python`, `git diff --stat`) before the next edit. {ev}")
        return (f"If `{f.subject}` fails twice with the same error, don't run it a third time: read the error and "
                f"change the command. {ev}")
    if f.kind == "patching_plateau":
        return (f"When an edit to `{f.subject}` doesn't raise the number of passing tests, read the failing "
                f"test's assertion before the next edit. {ev}")
    if f.kind == "repeated_read":
        return f"Read `{f.subject}` once per task and keep what you need; it was re-read unchanged. {ev}"
    if f.kind == "edit_rollback":
        return f"Before editing `{f.subject}`, decide between approaches; edits to it were rolled back. {ev}"
    if f.kind == "not_found":
        alt = f.best_alternative
        return (f"Use `{alt}`, not `{f.subject}`: `{f.subject}` is not installed here. {ev}" if alt
                else f"`{f.subject}` is not installed here; find the right command before using it. {ev}")
    if f.kind == "no_module":
        alt = f.best_alternative
        if alt and alt.startswith("PYTHONPATH="):
            return (f"Run tests with `{alt}`; without that PYTHONPATH they fail with `No module named {f.subject}`. "
                    f"{ev}")
        return (f"Run tests with `{alt}`; other runners fail with `No module named {f.subject}`. {ev}" if alt
                else f"`{f.subject}` isn't importable by the default interpreter; find the project's own "
                     f"interpreter before running tests. {ev}")
    if f.kind == "slow_suite":
        return (f"The full suite (`{f.subject}`) takes about {f.minutes / f.count:.1f} minutes. While working, "
                "run only the tests that cover the change, by file or name; run the full suite once, before "
                f"finishing. {ev}")
    if f.kind == "refused_group":
        return f"Don't wrap Bash commands in `( … )` groups; Claude Code refuses them. Run them one per call. {ev}"
    return f"{f.subject} {ev}"


def render_block(rules: list[str]) -> str:
    return "\n".join([HEADING, "", BEGIN, *[f"- {r}" for r in rules], END]) + "\n"


def update_claude_md(existing: str, rules: list[str]) -> str:
    """The new CLAUDE.md text. Replaces our block if present (only it), else appends it."""
    block = render_block(rules)
    begins, ends = existing.count(_BEGIN_MARK), existing.count(END)
    if begins != ends or begins > 1 or (begins and not _BLOCK.search(existing)):
        raise MarkerError(f"found {begins} begin and {ends} end guardrail markers; fix them by hand "
                          f"(or delete the whole '{HEADING}' section) and run again")
    if _BLOCK.search(existing):
        return _BLOCK.sub(lambda _m: block, existing, count=1)
    if not existing or existing.endswith("\n\n"):
        sep = ""
    else:
        sep = "\n" if existing.endswith("\n") else "\n\n"
    return existing + sep + block


@dataclass
class HealPlan:
    """What heal would write, worked out but not written."""
    target: Path
    sessions: int = 0
    calls: int = 0
    spend_usd: float = 0.0
    frictions: list[Friction] = field(default_factory=list)
    rules: list[str] = field(default_factory=list)
    existing: str = ""
    new: str = ""
    error: str | None = None

    @property
    def changes(self) -> bool:
        return self.error is None and self.new != self.existing

    def diff(self) -> str:
        """The exact change, as a unified diff of CLAUDE.md."""
        lines = difflib.unified_diff(self.existing.splitlines(), self.new.splitlines(),
                                     "a/CLAUDE.md" if self.existing else "/dev/null", "b/CLAUDE.md", lineterm="")
        return "\n".join(lines)

    def write(self) -> None:
        """Write it, unless CLAUDE.md is no longer the file the diff was made against."""
        now = self.target.read_text() if self.target.is_file() else ""
        if now != self.existing:
            raise MarkerError(f"{self.target} changed since the diff was made")
        self.target.write_text(self.new)


def plan_heal(project_dir: str | None, all_projects: bool = False, transcripts: str | None = None) -> HealPlan:
    root = Path(transcripts or os.environ.get("CLAUDE_TRANSCRIPT_DIR") or Path.home() / ".claude/projects")
    project = None if all_projects else Path(os.path.realpath(project_dir or "."))
    reports = []
    for path in _project_transcripts(root, project):
        try:
            r = audit_file(path)
        except Exception:  # noqa: BLE001  - one unreadable transcript must not stop the rest
            continue
        if _in_project(r.cwd, project):
            reports.append((r.session_id or Path(path).stem, r))
    target = Path(project_dir or ".") / "CLAUDE.md"
    plan = HealPlan(target, len(reports), sum(len(r.calls) for _, r in reports),
                    sum(r.total_spend_usd for _, r in reports), mine(reports, project))
    plan.existing = plan.new = target.read_text() if target.is_file() else ""
    plan.rules = [rule(f) for f in plan.frictions[:8]]
    if plan.rules:
        try:
            plan.new = update_claude_md(plan.existing, plan.rules)
        except MarkerError as e:
            plan.error = str(e)
    return plan


def heal(project_dir: str | None, all_projects: bool = False, apply: bool = False,
         transcripts: str | None = None, out=None) -> dict:
    out = out or sys.stdout
    p = plan_heal(project_dir, all_projects, transcripts)
    where = "all projects" if all_projects else os.path.realpath(project_dir or ".")
    print(f"reckon heal: {p.sessions} sessions, {p.calls} tool calls, ${p.spend_usd:.2f} of spend in {where}", file=out)
    if not p.frictions:
        print("\nNo recurring traps found. Nothing to add to CLAUDE.md.", file=out)
        return {"sessions": p.sessions, "frictions": [], "rules": [], "written": False}
    print("\nTop time and budget sinks:", file=out)
    for i, f in enumerate(p.frictions[:3], 1):
        print(f"  {i}. {diagnose(f)}", file=out)
    print(f"\n{render_block(p.rules)}", file=out)
    done = {"sessions": p.sessions, "frictions": [diagnose(f) for f in p.frictions], "rules": p.rules,
            "written": False, "path": str(p.target)}
    if p.error:
        print(f"Not writing {p.target}: {p.error}.", file=out)
        return {**done, "error": p.error}
    if not p.changes:
        print(f"{p.target} is already up to date.", file=out)
    elif apply:
        p.write()
        done["written"] = True
        print(f"Wrote the guardrails to {p.target}.", file=out)
    else:
        print(f"Preview only. Run `reckon heal --apply` to write this block to {p.target}.", file=out)
    return done


def _positive(text: str) -> int:
    if not text.isdigit() or int(text) < 1:
        raise argparse.ArgumentTypeError("give a whole number of days, 1 or more")
    return int(text)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="reckon", description="reckon: spend reports, loop recovery and repo "
                                 "hardening for Claude Code")
    ap.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = ap.add_subparsers(dest="command", required=True)
    h = sub.add_parser("heal", help="learn this repo's recurring agent traps and write CLAUDE.md guardrails")
    h.add_argument("--project-dir", default=".", help="the repo (default: current directory)")
    h.add_argument("--all", action="store_true", help="learn from every project's sessions, not just this repo's")
    h.add_argument("--apply", action="store_true", help="write the guardrails to CLAUDE.md (default: preview)")
    h.add_argument("--transcripts", help="transcript root (default: ~/.claude/projects)")
    r = sub.add_parser("report", help="total what your agents spent, and lost to loops, across past sessions; "
                       "reads local transcripts, prints totals only, sends nothing")
    r.add_argument("--days", type=_positive, help="only the last N days (default: all the history Claude Code kept)")
    r.add_argument("--json", action="store_true", help="the same totals as JSON, to read and then share if you like")
    r.add_argument("--include-temp", action="store_true", help="count sessions run in temp folders too")
    r.add_argument("--transcripts", help="transcript root (default: ~/.claude/projects)")
    args = ap.parse_args(argv)
    if args.command == "report":
        from .report import report

        return report(args.days, args.json, args.include_temp, args.transcripts)
    if args.command == "heal":
        heal(args.project_dir, args.all, args.apply, args.transcripts)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
