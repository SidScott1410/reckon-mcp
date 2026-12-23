"""Which tests failed in one run of a check, and what changed between two runs of it.

    before, after = TestRun.read(argv, ok, output), TestRun.read(argv, ok, output)
    delta(before, after, text) -> Delta: fixed, new_failures, still_failing, and whether that settles the task

A repository often has tests that fail for reasons of their own. If one of them is in the check, a correct fix still
leaves the check red. So the check is run before the work starts too, and only what changed is held against the worker.

That is only sound when both lists of failures are complete, so a list is used only if it agrees with the runner's own
count. A run that stopped early, crashed, or can't be read has no list, and then the check has to pass outright.
Read: pytest, unittest and Django, sympy's bin/test, go test, cargo test, jest and vitest.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_STOPS_EARLY = re.compile(r"-x|-[a-wyzA-Z]*x|--exitfirst|--maxfail(?:=.*)?|--failfast|-f|--fail-fast|--bail(?:=.*)?"
                          r"|--sw|--stepwise|--lf|--last-failed|--nf|--ff|--failed-first|--onlyFailures|-failfast")
_STOPPED = re.compile(r"!+ (?:stopping after|Interrupted: (?!\d+ errors? during collection)|KeyboardInterrupt|"
                      r"_pytest\.outcomes\.Exit)|^INTERNALERROR>|Test suite failed to run|\[build failed\]"
                      r"|\[setup failed\]|^panic: |^error: could not compile|^Fatal Python error", re.M)


@dataclass(frozen=True)
class TestId:
    __test__ = False  # pytest: not a test class
    text: str  # as the runner names it
    name: str  # the function, without parameters
    file: str | None = None
    cls: str | None = None
    module: str | None = None  # dotted, from unittest

    def __str__(self) -> str:
        return self.text


# ---------------------------------------------------------------- the runners

_PYTEST = re.compile(r"^(?:FAILED|ERROR) (\S+?\.\w+(?:::[^\[\s]+)?(?:\[.*?\])?)(?= - |\s*$)", re.M)
_PYTEST_SUM = re.compile(r"^[=\s]*((?:\d+ [a-z]+(?:, )?)+) in [\d.]+s", re.M)
_UNITTEST = re.compile(r"^(?:FAIL|ERROR): (.+)$", re.M)
_UNITTEST_RAN = re.compile(r"^Ran (\d+) tests? in", re.M)
_UNITTEST_SUM = re.compile(r"^FAILED \(([^)]*)\)", re.M)
_SYMPY = re.compile(r"^_{3,} (\S+\.py):(\w+) _{3,}$", re.M)
_SYMPY_SUM = re.compile(r"^[= ]*tests finished: ((?:\d+ [a-z ]+?,\s+)+)in [\d.]+ seconds", re.M)
_GO = re.compile(r"^(\s*)--- FAIL: (\S+)|^(?:FAIL|ok)[ \t]+(\S+)", re.M)
_CARGO = re.compile(r"^test (\S+)(?: - [^\n]*?)? \.\.\. FAILED", re.M)
_CARGO_SUM = re.compile(r"^test result: \w+\. (\d+) passed; (\d+) failed", re.M)
_JEST = re.compile(r"^\s*● (.+ › .+|[^\n›]+?)\s*$", re.M)
_JEST_SUM = re.compile(r"^Tests:\s+(?:(\d+) failed, )?.*?(\d+) total", re.M)
_VITEST = re.compile(r"^\s*FAIL\s+(\S+\.[jt]sx?) > (.+?)\s*$", re.M)
_VITEST_SUM = re.compile(r"^\s*Tests\s+(?:(\d+) failed)?.*?\((\d+)\)", re.M)


def _pytest_id(text: str) -> TestId:
    path, _, rest = text.partition("::")
    parts = re.sub(r"\[.*\]$", "", rest).split("::") if rest else [path]
    return TestId(text, parts[-1], path, parts[-2] if len(parts) > 1 else None)


def _unittest_id(text: str) -> TestId:
    m = re.match(r"(\S+) \(([\w.]+)\)", text)
    if not m:
        return TestId(text, text.split()[0])
    dotted = m[2].split(".")
    if dotted[-1] == m[1]:  # Python 3.11 and later repeat the method
        dotted.pop()
    return TestId(text, m[1], None, dotted[-1], ".".join(dotted[:-1]) or None)


def _read(text: str) -> tuple[list[TestId], int, int] | None:
    """(failing tests, how many failed by the runner's own count, how many ran), from the first runner that fits."""
    if found := list(_PYTEST_SUM.finditer(text)):
        n = {k.rstrip("s") if k.startswith("error") else k: int(v)
             for v, k in re.findall(r"(\d+) ([a-z]+)", found[-1][1])}
        bad = n.get("failed", 0) + n.get("error", 0)
        return [_pytest_id(x) for x in _PYTEST.findall(text)], bad, bad + sum(
            n.get(k, 0) for k in ("passed", "skipped", "xfailed", "xpassed"))
    if found := list(_SYMPY_SUM.finditer(text)):
        n = {k: int(v) for v, k in re.findall(r"(\d+) ([a-z ]+?),", found[-1][1])}
        ids = [TestId(f"{f}:{name}", name, f) for f, name in _SYMPY.findall(text)]
        bad = n.get("failed", 0) + n.get("exceptions", 0)
        return ids, bad, sum(n.values())
    if ran := _UNITTEST_RAN.findall(text):
        said = _UNITTEST_SUM.findall(text)
        n = dict(re.findall(r"(failures|errors|unexpected successes)=(\d+)", said[-1])) if said else {}
        return [_unittest_id(x.strip()) for x in _UNITTEST.findall(text)], sum(map(int, n.values())), int(ran[-1])
    if found := _CARGO_SUM.findall(text):
        ids = [TestId(x, x.split("::")[-1]) for x in _CARGO.findall(text)]
        return ids, sum(int(b) for _, b in found), sum(int(a) + int(b) for a, b in found)
    if m := _JEST_SUM.search(text):
        names = dict.fromkeys(x.strip() for x in _JEST.findall(text))
        return [TestId(x, x.split(" › ")[-1]) for x in names], int(m[1] or 0), int(m[2])
    if m := _VITEST_SUM.search(text):
        pairs = dict.fromkeys(_VITEST.findall(text))
        return [TestId(f"{f} > {x}", x.split(" > ")[-1], f) for f, x in pairs], int(m[1] or 0), int(m[2])
    return _go(text)


def _go(text: str) -> tuple[list[TestId], int, int] | None:
    """go test prints no count, but each package ends with a line of its own; without one it was cut off."""
    out, waiting, ended = [], [], 0
    for m in _GO.finditer(text):
        if m[2]:
            waiting.append(m[2])
        elif m[3]:
            if m[0].startswith("FAIL"):
                ended += 1
                if not waiting:
                    return None  # the package failed without naming a test
                parents = {w.rsplit("/", 1)[0] for w in waiting if "/" in w}
                out += [TestId(f"{m[3]}.{w}", w.split("/")[0], None) for w in waiting if w not in parents]
            waiting = []
    return (out, len(out), 0) if ended and not waiting else None


@dataclass
class TestRun:
    __test__ = False
    ok: bool
    output: str = ""
    failed: list[TestId] | None = None  # None: it failed, and which tests did can't be told for certain
    total: int = 0

    @classmethod
    def read(cls, argv: list[str], ok: bool, output: str) -> TestRun:
        text = _ANSI.sub("", output)
        got = _read(text)
        run = cls(ok, output, [] if ok else None, got[2] if got else 0)
        if ok or got is None or _STOPPED.search(text) or any(_STOPS_EARLY.fullmatch(a) for a in argv[1:]):
            return run
        if re.search(r"\bcargo\b", " ".join(argv[:4])) and "--no-fail-fast" not in argv:
            return run  # it stops after the first test binary with a failure
        ids, count, _ = got
        if ids and len(set(ids)) == len(ids) == count:
            run.failed = ids
        return run


def failure_excerpt(output: str, t: TestId, lines: int = 22) -> str:
    """The end of what the runner printed about one failing test: the assertion, and the lines that led to it."""
    text = _ANSI.sub("", output or "")
    label = re.sub(r"^.*?\.\w+::", "", t.text).replace("::", ".") if t.file and "::" in t.text else t.text
    heads = [rf"^_{{3,}} (?:ERROR at \w+ of )?{re.escape(label)} _{{3,}}$", rf"^(?:FAIL|ERROR): {re.escape(t.text)}$",
             rf"^\s*--- FAIL: {re.escape(t.name)}\b.*$", rf"^---- {re.escape(t.text)} stdout ----$",
             rf"^\s*● {re.escape(t.text)}\s*$", rf"^\s*FAIL\s+{re.escape(t.text)}\s*$"]
    m = next((m for h in heads if (m := re.search(h, text, re.M))), None)
    if m is None:
        return next((ln[:300] for ln in text.splitlines() if ln.startswith(("FAILED ", "ERROR ")) and t.text in ln), "")
    body = text[m.end():]
    end = re.search(r"^(?:_{3,} .+ _{3,}|={3,}.*|(?:FAIL|ERROR): .+|\s*--- (?:FAIL|PASS).*|FAIL\s.*|---- .+ ----"
                    r"|failures:|\s*● .+|Ran \d+ tests? in.*|[= ]*tests finished: .*|⎯{5,}.*)$", body, re.M)
    rows = [r[:220].rstrip() for r in body[:end.start() if end else None].splitlines() if r.strip(" -")]
    return "\n".join(rows[-lines:])


# ---------------------------------------------------------------- before against after


@dataclass
class Delta:
    """What the work did to the check."""
    verdict: str  # "passed", "passed_except_known" (only old, unrelated failures are left), "undecided" or "failed"
    detail: str = ""
    fixed: list[str] = field(default_factory=list)
    new_failures: list[str] = field(default_factory=list)
    still_failing: list[str] = field(default_factory=list)
    readable: bool = True  # False when the failures couldn't be compared test by test
    before: int = 0  # how many failed
    after: int = 0

    def report(self, most: int = 12) -> dict:
        def some(xs: list[str]) -> list[str]:
            return xs[:most] + ([f"and {len(xs) - most} more"] if len(xs) > most else [])
        if not self.readable:
            return {"verdict": self.verdict, "detail": self.detail}
        return {"verdict": self.verdict, "baseline_failed": self.before, "post_worker_failed": self.after,
                "new_failures": len(self.new_failures), "fixed": some(self.fixed),
                **({"newly_failing": some(self.new_failures)} if self.new_failures else {}),
                **({"failed_before_too": some(self.still_failing)} if self.still_failing else {}),
                **({"detail": self.detail} if self.detail else {})}


def named(tests: list[TestId], text: str) -> list[TestId]:
    """The tests that a task or a command asks for by name."""
    text = re.sub(r"[\w./-]*\w\.(?:py|[jt]sx?|go|rs)\b", " ", text)  # naming a file isn't naming a test in it
    words = set(re.findall(r"\w+", text))
    return [t for t in tests if (t.name in words if re.fullmatch(r"\w+", t.name) else t.name in text)]


def delta(before: TestRun | None, after: TestRun, text: str) -> Delta:
    """`text` is what the task, the user's request and the command say; the tests they name have to pass."""
    old = {str(t): t for t in (before.failed or [])} if before else {}
    if after.ok:
        # one that no longer runs hasn't been fixed
        if before and before.failed and 0 < after.total < before.total:
            return Delta("undecided", f"the check passes, but it ran {after.total} tests, and {before.total} before "
                         "the work started", readable=False)
        why = "it passed before the work started too, so it shows that nothing broke, not that the task is done" \
            if before and before.ok else ""
        return Delta("passed", why, fixed=list(old), before=len(old), readable=bool(old or (before and before.ok)))
    if before is None or before.failed is None or after.failed is None:
        return Delta("failed", "the check doesn't pass", readable=False)
    now = {str(t): t for t in after.failed}
    d = Delta("failed", "", [t for t in old if t not in now], [t for t in now if t not in old],
              [t for t in now if t in old], True, len(old), len(now))
    if before.ok or d.new_failures:
        d.detail = "it broke tests that passed before, or added tests that fail"
    elif after.total < before.total:
        d.detail = f"it ran {after.total} tests, and {before.total} before the work started"
    elif not d.fixed:
        d.detail = "it fixed none of the failing tests"
    elif left := named([now[t] for t in d.still_failing], text):
        d.detail = "a test the task names still fails: " + ", ".join(map(str, left[:5]))
    elif named([old[t] for t in d.fixed], text):
        d.verdict = "passed_except_known"
        d.detail = "every test the task names passes now; what still fails had failed before the work started"
    else:
        d.verdict = "undecided"
        d.detail = ("nothing broke and some tests were fixed, but others that failed before still do, and the task "
                    "named no test, so it can't be told whether they are part of it")
    return d
