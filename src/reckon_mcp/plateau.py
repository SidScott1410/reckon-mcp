"""Patching plateaus: edit, test, edit, test, and the passing-test count never rises.

A plateau is the loop that `bash_retry` cannot see: each run fails *differently* (the agent's patches
do change the output), so no two failures are identical, yet no patch makes another test pass. The
agent is changing code without changing its understanding.

One cycle is one or more successful edits to source (non-test) files followed by a test run whose
pass count can be read. A cycle is flat when passed_k <= passed_{k-1}. Three flat cycles in a row,
all within the same few source files (at most PLATEAU_MAX_FILES, so bouncing between cart.py and
pricing.py counts), trip the breaker.

Protections, so ordinary work never trips it (the same ones the v0.1 rules use):
  - progress resets: a cycle that raises the pass count, or a green run
  - looking resets: reading a test file (Read, or cat/sed/grep of one) or checking the environment
    (`which`, `pip show`, `__file__`, `sys.path`, `__pycache__`, ...)
  - editing a test file resets (the target moved)
  - refused calls and repeats the user asked for are ignored
  - runs that select tests (`::name`, `-k`, `--lf`) or change the suite size are not compared
  - a test run whose counts can't be read changes nothing

The ledger replays a transcript through PlateauTracker; the hook keeps one per session in sqlite
(as_dict / from_dict), so both apply exactly the same rule.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

PLATEAU_CYCLES = 3
PLATEAU_MAX_FILES = 3  # a plateau is patching the same few files; widening past this is new work
EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}

_TEST_FILE = re.compile(r"(?:^|/)(?:tests?/|test_[^/]*\.py$|[^/]*_test\.py$|[^/]*\.(?:test|spec)\.[jt]sx?$"
                        r"|conftest\.py$)")
_READS_TEST = re.compile(r"\b(?:cat|head|tail|sed|less|more|bat|grep|rg|awk|nl)\b[^|;&]*?(?:\btests?/|\btest_\w*\.py|"
                         r"\w+_test\.py|conftest\.py)")
_ENV_CHECK = re.compile(
    r"\bwhich\b|\btype -a\b|\bcommand -v\b|__file__|sys\.path|sys\.executable|sys\.version|"
    r"\bpip3? (?:show|list|freeze)\b|__pycache__|\.pyc\b|\bprintenv\b|(?:^|[\s;&|])env(?:\s|$)|"
    r"site-packages|importlib|python3? -V\b|--version\b")

# pytest: "2 failed, 3 passed, 1 error in 0.12s"; unittest: "Ran 5 tests" + "OK" / "FAILED (failures=1, errors=1)"
_PYTEST_SUMMARY = re.compile(r"^[=\s]*((?:\d+ (?:passed|failed|errors?|skipped|xfailed|xpassed|deselected|warnings?)"
                             r"(?:, )?)+) in [\d.]+s", re.M)
_UNITTEST_RAN = re.compile(r"^Ran (\d+) tests? in", re.M)
_UNITTEST_FAILED = re.compile(r"^FAILED \(([^)]*)\)", re.M)
_UNITTEST_OK = re.compile(r"^OK\b", re.M)


def is_test_file(path: str) -> bool:
    return bool(path) and bool(_TEST_FILE.search(path))


def parse_test_counts(text: str) -> tuple[int, int] | None:
    """(passed, total) from a test runner's summary, or None if it isn't there (e.g. cut off by head)."""
    text = text or ""
    summaries = list(_PYTEST_SUMMARY.finditer(text))
    if summaries:
        m = summaries[-1]
        counts = {k: int(n) for n, k in re.findall(r"(\d+) (passed|failed|errors?)", m.group(1))}
        passed = counts.get("passed", 0)
        failed = counts.get("failed", 0) + counts.get("error", 0) + counts.get("errors", 0)
        return (passed, passed + failed) if passed + failed else None
    ran = _UNITTEST_RAN.search(text)
    if ran:
        total = int(ran.group(1))
        failed = _UNITTEST_FAILED.search(text)
        if failed:
            bad = sum(int(n) for n in re.findall(r"(?:failures|errors)=(\d+)", failed.group(1)))
            return (max(total - bad, 0), total)
        if _UNITTEST_OK.search(text):
            return (total, total)
    return None


def edited_path(tool: str, inp: dict) -> str:
    return str(inp.get("file_path") or inp.get("notebook_path") or "")


@dataclass
class PlateauTracker:
    last_passed: int | None = None
    last_total: int | None = None
    flat: int = 0  # consecutive flat cycles
    files: list[str] = field(default_factory=list)  # source files the current plateau involves
    pending: list[str] = field(default_factory=list)  # source files edited since the last test run
    cycle_calls: list[int] = field(default_factory=list)  # call indices of the flat cycles (edits + runs)
    pending_calls: list[int] = field(default_factory=list)
    recent_edits: list[str] = field(default_factory=list)  # last few source files edited, for the brief

    def as_dict(self) -> dict:
        return dict(self.__dict__)

    @classmethod
    def from_dict(cls, d: dict | None) -> PlateauTracker:
        return cls(**d) if d else cls()

    def _reset(self) -> None:
        self.flat, self.files, self.cycle_calls = 0, [], []

    def observe(self, tool: str, inp: dict, output: str, is_error: bool, index: int = -1) -> bool:
        """Feed one tool call (not refused, not excused). Returns True if this call trips the breaker."""
        from .ledger import _SELECTS_TESTS, _runs_tests  # ledger imports this module lazily

        if tool in EDIT_TOOLS:
            path = edited_path(tool, inp)
            if is_error or not path:
                return False
            if is_test_file(path):  # the target moved: not the same plateau
                self._reset()
                self.pending, self.pending_calls = [], []
                return False
            if path not in self.pending:
                self.pending.append(path)
            self.recent_edits = [p for p in self.recent_edits if p != path][-4:] + [path]
            self.pending_calls.append(index)
            return False
        if tool == "Read":
            if is_test_file(str(inp.get("file_path", ""))):
                self._reset()
            return False
        if tool != "Bash":
            return False
        cmd = str(inp.get("command", ""))
        if _READS_TEST.search(cmd) or _ENV_CHECK.search(cmd):
            self._reset()
        if not _runs_tests(cmd) or _SELECTS_TESTS.search(cmd):
            return False
        counts = parse_test_counts(output)
        if counts is None:
            return False
        passed, total = counts
        edited, edit_calls = self.pending, self.pending_calls
        self.pending, self.pending_calls = [], []
        comparable = self.last_passed is not None and self.last_total == total
        prev = self.last_passed
        self.last_passed, self.last_total = passed, total
        if passed == total or not comparable or passed > (prev or 0):
            self._reset()  # green, the first comparable run (a new baseline), or progress
            return False
        if not edited:
            return False  # a re-run with no edit is not a patching cycle (bash_retry covers re-runs)
        if self.files and len(set(edited) | set(self.files)) > PLATEAU_MAX_FILES:
            self._reset()  # the work widened to other files: a new plateau may start here
        self.flat += 1
        self.files = sorted(set(self.files) | set(edited))
        self.cycle_calls += [*edit_calls, index]
        return self.flat >= PLATEAU_CYCLES
