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

import os
import re
from dataclasses import dataclass, field, fields

PLATEAU_CYCLES = 3
PLATEAU_MAX_FILES = 3  # a plateau is patching the same few files; widening past this is new work
EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}

_TEST_FILE = re.compile(r"(?:^|/)(?:tests?/|test_[^/]*\.py$|[^/]*_test\.py$|[^/]*\.(?:test|spec)\.[jt]sx?$"
                        r"|conftest\.py$)")
# Looking is judged per command segment (`a && b; c | d`), by the command that leads it, so a test
# run's own arguments (`--import-mode=importlib`, `env PYTHONPATH=src pytest`) never count as looking.
_SEGMENTS = re.compile(r"&&|\|\||;|\||\n")
_LEAD = re.compile(r"^\s*[({]*\s*((?:[A-Z_][A-Z0-9_]*=\S*\s+)*)(\S+)\s*(.*)$", re.S)
_READERS = {"cat", "head", "tail", "sed", "less", "more", "bat", "grep", "rg", "awk", "nl", "view"}
_LOOKERS = {"which", "whereis", "printenv", "type"}
_FILE_TOOLS = {"ls", "find", "stat", "file", "od", "xxd", "hexdump", "rm", "du"}
_TEST_ARG = re.compile(r"(?:^|[\s/'\"])(?:tests?/|test_\w*\.py\b|\w+_test\.py\b|conftest\.py\b)")
_PROBE = re.compile(r"__file__|sys\.path|sys\.executable|sys\.version|importlib|site-packages|__cached__|"
                    r"cache_from_source|__spec__")
_CACHE = re.compile(r"__pycache__|\.pyc\b")
# the agent checking its own work without the test runner: running a script or inline code
_SELF_CHECK = re.compile(r"(?:^|[\s;&|(])(?:\S*/)?(?:python[\d.]*|node|ruby|uv run python[\d.]*)\s+"
                         r"(?!-m\s+(?:pip|venv)\b)(?!-V\b|--version\b)\S")
_PYTHON_C = re.compile(r"(?:^|[\s;&|(])(?:\S*/)?python[\d.]*\s+-[a-zA-Z]*c\s(.*)", re.S)

# pytest: "2 failed, 3 passed, 1 error, 1 rerun in 0.12s"; unittest: "Ran 5 tests" + "OK" / "FAILED (...)"
_PYTEST_SUMMARY = re.compile(r"^[=\s]*((?:\d+ [a-z]+(?:, )?)+) in [\d.]+s", re.M)
_ANSI = re.compile(r"\x1b\[[0-9;]*m")
# sympy's bin/test, centred, padded with `=` when it fits and wrapped after a comma when it doesn't:
# "=== tests finished: 10 passed, 1 failed, \n2 exceptions, in 1.20 seconds ==="
_SYMPY_SUMMARY = re.compile(r"^[= ]*tests finished: ((?:\d+ [a-z ]+?,\s+)+)in [\d.]+ seconds", re.M)
_UNITTEST_RAN = re.compile(r"^Ran (\d+) tests? in", re.M)
_UNITTEST_FAILED = re.compile(r"^FAILED \(([^)]*)\)", re.M)
_UNITTEST_OK = re.compile(r"^OK\b", re.M)


def _relative(path: str, root: str) -> str:
    root = root.rstrip("/")
    return path[len(root) + 1:] if root and path.startswith(root + "/") else path


def outside(path: str, root: str) -> bool:
    """Is this an absolute path outside the project? (The agent's own scratch scripts, say: writing those
    is working the problem out, not patching the code under test.) Symlinks such as /tmp are resolved."""
    if not root or not path.startswith("/"):
        return False
    r = os.path.realpath(root).rstrip("/")
    return not (path.startswith(root.rstrip("/") + "/") or os.path.realpath(path).startswith(r + "/"))


def is_test_file(path: str, root: str = "") -> bool:
    """A test file, judged on the path inside the project (a project under ~/tests/ is not all tests)."""
    return bool(path) and bool(_TEST_FILE.search(_relative(path, root)))


def looks(cmd: str, root: str = "") -> bool:
    """Does this Bash command read a test file or check the environment (in any of its segments)?"""
    cmd = cmd.replace(root.rstrip("/") + "/", "") if root else cmd
    probe = _PYTHON_C.search(cmd)  # its quoted code may hold `;`, so it is judged before splitting
    if probe and _PROBE.search(probe.group(1)):
        return True
    for seg in _SEGMENTS.split(cmd):
        m = _LEAD.match(seg)
        if not m:
            continue
        _env, word, rest = m.groups()
        word = word.rsplit("/", 1)[-1]
        if word in ("cd", "time", "sudo", "nice", "exec") and rest:  # look past a wrapper
            if looks(rest.split(" ", 1)[-1] if word == "cd" else rest):
                return True
            continue
        if word in _READERS and _TEST_ARG.search(" " + rest):
            return True
        if word in _LOOKERS or (word == "command" and rest.startswith("-v")):
            return True
        if word == "env" and not re.match(r"[A-Z_][A-Z0-9_]*=|-", rest):  # bare `env`, not `env X=1 cmd`
            return True
        if word in ("pip", "pip3") and re.match(r"(?:show|list|freeze)\b", rest):
            return True
        if re.fullmatch(r"python[\d.]*", word):
            if re.match(r"(?:-V|--version)\s*$", rest) or re.match(r"-m pip (?:show|list|freeze)\b", rest):
                return True
            if re.match(r"-[a-zA-Z]*c\b", rest) and _PROBE.search(rest):
                return True
        if re.fullmatch(r"[\w.-]+", word) and re.fullmatch(r"--version\s*", rest):
            return True
        if word in _FILE_TOOLS and _CACHE.search(rest):
            return True
    return False


def parse_test_counts(text: str) -> tuple[int, int] | None:
    """(passed, total) from a test runner's summary, or None if it isn't there (e.g. cut off by head)."""
    text = _ANSI.sub("", text or "")
    summaries = list(_PYTEST_SUMMARY.finditer(text))
    if summaries:
        m = summaries[-1]
        counts = {k: int(n) for n, k in re.findall(r"(\d+) (passed|failed|errors?)\b", m.group(1))}
        passed = counts.get("passed", 0)
        failed = counts.get("failed", 0) + counts.get("error", 0) + counts.get("errors", 0)
        return (passed, passed + failed) if passed + failed else None
    sympy = list(_SYMPY_SUMMARY.finditer(text))
    if sympy:
        counts = {k: int(n) for n, k in re.findall(r"(\d+) ([a-z ]+?),", sympy[-1].group(1))}
        passed = counts.get("passed", 0)
        bad = sum(v for k, v in counts.items() if k in ("failed", "exceptions", "exception"))
        return (passed, passed + bad) if passed + bad else None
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
    best_passed: int | None = None  # the most tests passing at this suite size: progress means beating it
    root: str = ""  # the project directory, so paths are judged inside it
    test_cmd: list[str] = field(default_factory=list)  # the agent's own last test command (argv), for shadow runs
    test_dir: str = ""
    shadow_off: bool = False  # a shadow run timed out: no more this session
    shadow_runs: int = 0  # all shadow runs this session (for evals)
    source_edits: int = 0  # edits to the project's own non-test files this session
    red_stops: int = 0  # times the Stop hook held a stop on a red suite (at most once a session)
    shadow_cycles: int = 0  # how many of the current flat cycles were measured by a shadow run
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
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in (d or {}).items() if k in known})  # state from another version

    def _reset(self) -> None:
        self.flat, self.files, self.cycle_calls, self.shadow_cycles = 0, [], [], 0
        # looking resets the plateau but not the best count: the next cycle must still beat it

    def observe(self, tool: str, inp: dict, output: str, is_error: bool, index: int = -1) -> bool:
        """Feed one tool call (not refused, not excused). Returns True if this call trips the breaker."""
        from .ledger import _SELECTS_TESTS, _runs_tests  # ledger imports this module lazily

        if tool in EDIT_TOOLS:
            path = edited_path(tool, inp)
            if is_error or not path or outside(path, self.root):
                return False
            if is_test_file(path, self.root):  # the target moved: not the same plateau
                self._reset()
                self.pending, self.pending_calls = [], []
                return False
            self.source_edits += 1
            if path not in self.pending:
                self.pending.append(path)
            self.recent_edits = [p for p in self.recent_edits if p != path][-4:] + [path]
            self.pending_calls.append(index)
            return False
        if tool == "Read":
            if is_test_file(str(inp.get("file_path", "")), self.root):
                self._reset()
            return False
        if tool != "Bash":
            return False
        cmd = str(inp.get("command", ""))
        if looks(cmd, self.root):
            self._reset()
        if not _runs_tests(cmd) or _SELECTS_TESTS.search(cmd):
            return False
        counts = parse_test_counts(output)
        if counts is None:
            return False
        from .shadow import test_command

        found = test_command(cmd, self.root)
        if found:
            self.test_cmd, self.test_dir = found
        return self.cycle(*counts, index)

    def wants_shadow(self, tool: str, inp: dict) -> bool:
        """Should the hook measure progress itself? Yes when the agent edited source and is now checking
        its work some other way than the test runner (a probe script, `python -c`), so no count shows."""
        from .shadow import test_command

        if tool != "Bash" or not self.pending or not self.test_cmd or not self.test_dir or self.shadow_off:
            return False
        cmd = str(inp.get("command", ""))
        # judged per segment, so `cd ~/src/pytest-plugin && python3 probe.py` is still a check of its own
        return test_command(cmd, self.root) is None and bool(_SELF_CHECK.search(cmd))

    def cycle(self, passed: int, total: int, index: int = -1, shadow: bool = False) -> bool:
        """One edit -> measure cycle ending in (passed, total). Returns True if it trips the breaker."""
        edited, edit_calls = self.pending, self.pending_calls
        self.pending, self.pending_calls = [], []
        comparable = self.best_passed is not None and self.last_total == total
        best = self.best_passed
        self.last_passed, self.last_total = passed, total
        if passed == total or not comparable or passed > (best or 0):
            self._reset()  # green, the first comparable run (a new baseline), or a new best
            self.best_passed = passed
            return False
        if not edited:
            return False  # a re-run with no edit is not a patching cycle (bash_retry covers re-runs)
        if self.files and len(set(edited) | set(self.files)) > PLATEAU_MAX_FILES:
            self._reset()  # the work widened to other files: a new plateau may start here
        self.flat += 1
        self.shadow_cycles += int(shadow)
        self.files = sorted(set(self.files) | set(edited))
        self.cycle_calls += [*edit_calls, index]
        return self.flat >= PLATEAU_CYCLES
