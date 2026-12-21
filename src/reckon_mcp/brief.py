"""Fresh-Eyes brief: the ground truth an agent stuck in a loop has stopped looking at, read from disk.

When the breaker trips, the hook puts this brief straight into what Claude reads next, so recovering
costs no extra turns: no tool to load, no audit to call. `get_fresh_eyes_brief` (MCP) builds the same
thing on demand, from the latest transcript, for Claude or a clean sub-agent.

It holds only facts, each read fresh:
  - the failing tests' source (the function, from the test file, via ast) and their assertion lines
  - `git diff --stat`: what the agent has actually changed
  - which `python`, `python3` and `pytest` are on PATH, and whether the project has its own venv
  - stale bytecode: an unchecked-hash .pyc in __pycache__, which Python loads without checking the
    source, so edits to that file silently have no effect

Every step is bounded (file count, line count, subprocess timeouts) so the hook stays fast.
"""
from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

MAX_TESTS = 3
MAX_TEST_LINES = 18
MAX_PY_FILES = 400
_SKIP_DIRS = {".git", ".venv", "venv", "node_modules", ".tox", ".mypy_cache", ".pytest_cache", "site-packages"}

_PYTEST_FAILED = re.compile(r"^(?:FAILED|ERROR) ([^\s:]+\.py)::([\w:.]+)(?:\[[^\]]*\])?(?: - (.*))?$", re.M)
_PYTEST_SECTION = re.compile(r"^_{3,} (\S+) _{3,}$", re.M)
_UNITTEST_FAIL = re.compile(r"^(?:FAIL|ERROR): (\w+) \(([\w.]+)\)", re.M)
_ASSERT_LINE = re.compile(r"^(?:E\s{2,}.*|\w*(?:Error|Exception): .*|AssertionError.*)$", re.M)


def failing_tests(output: str) -> list[tuple[str | None, str]]:
    """[(file or None, test name)] from pytest or unittest output, in order, deduplicated."""
    found: list[tuple[str | None, str]] = []
    for m in _PYTEST_FAILED.finditer(output):
        found.append((m.group(1), m.group(2)))
    if not found:
        found += [(None, m.group(1).split("[")[0]) for m in _PYTEST_SECTION.finditer(output)]
    for m in _UNITTEST_FAIL.finditer(output):
        mod = m.group(2).split(".")
        found.append(("/".join(mod[:-2]) + ".py" if len(mod) > 2 else None, m.group(1)))
    seen, out = set(), []
    for f, name in found:
        if name not in seen:
            seen.add(name)
            out.append((f, name))
    return out[:MAX_TESTS]


MAX_CASES = 12
_SECTION = re.compile(r"^_{3,} (\S.*?) _{3,}$", re.M)
_E_LINE = re.compile(r"^E\s+(.*\S)", re.M)
_DATA_FILE = re.compile(r"""["']([\w./-]+\.(?:json|csv|tsv|ya?ml|toml|txt))["']""")


def failing_cases(output: str, limit: int = MAX_CASES) -> list[str]:
    """One line per failing case from pytest's failure sections: `case: assert got == want | where ...`.

    For data-driven tests this is the evidence that matters: every case's mismatch side by side, so
    a rule can be worked out from all of them at once instead of one at a time."""
    heads = list(_SECTION.finditer(output))
    cases = []
    for i, h in enumerate(heads):
        body = output[h.end(): heads[i + 1].start() if i + 1 < len(heads) else len(output)]
        e = [ln.strip() for ln in _E_LINE.findall(body)][:2]
        if e:
            cases.append(f"{h.group(1)}: " + " | ".join(x[:150] for x in e))
    return cases[:limit] + ([f"... and {len(cases) - limit} more"] if len(cases) > limit else [])


def data_files(root: Path, tests: list[dict]) -> list[str]:
    """Data files a failing test reads (string literals in its source or its module), with their size."""
    found = []
    for t in tests:
        path = root / t["file"] if t.get("file") else None
        try:
            module = path.read_text(errors="replace") if path and path.is_file() else (t.get("source") or "")
        except OSError:
            continue
        for name in dict.fromkeys(_DATA_FILE.findall(module)):
            for cand in (path.parent / name if path else None, root / name):
                if cand is not None and cand.is_file():
                    rel = str(cand.relative_to(root)) if cand.is_relative_to(root) else str(cand)
                    note = ""
                    if cand.suffix == ".json":
                        try:
                            obj = json.loads(cand.read_text())
                            note = f", {len(obj)} entries" if isinstance(obj, list | dict) else ""
                        except (OSError, ValueError):
                            pass
                    line = f"`{rel}`{note}: the failing test reads it, so its expected values come from there"
                    if line not in found:
                        found.append(line)
                    break
    return found[:4]


def assertion_lines(output: str, limit: int = 6) -> list[str]:
    seen, lines = set(), []
    for m in _ASSERT_LINE.finditer(output):
        line = m.group(0).strip()
        if line not in seen:
            seen.add(line)
            lines.append(line[:200])
    return lines[:limit]


def _py_files(root: Path):
    n = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS and not d.startswith(".")]
        for fn in filenames:
            if fn.endswith(".py"):
                n += 1
                if n > MAX_PY_FILES:
                    return
                yield Path(dirpath) / fn


def find_test_source(root: Path, file: str | None, name: str) -> tuple[str, str] | None:
    """(relative path, source of the test function) or None. `name` may be `Class.test_x` or `Class::test_x`."""
    parts = re.split(r"::|\.", name)
    func, cls = parts[-1], (parts[-2] if len(parts) > 1 else None)

    def candidates():
        if file and (root / file).is_file():
            yield root / file
        yield from (p for p in _py_files(root) if p.name.startswith("test") or p.name.endswith("_test.py"))

    for path in candidates():
        try:
            src = path.read_text(errors="replace")
            tree = ast.parse(src)
        except (OSError, SyntaxError, ValueError):
            continue
        scopes = [n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == cls] if cls else [tree]
        for node in (n for scope in scopes for n in ast.walk(scope)):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name == func:
                lines = src.splitlines()[node.lineno - 1: node.end_lineno]
                if len(lines) > MAX_TEST_LINES:
                    lines = lines[:MAX_TEST_LINES] + ["    ..."]
                return str(path.relative_to(root)), "\n".join(lines)
    return None


def stale_bytecode(root: Path) -> list[str]:
    """Unchecked-hash .pyc files: Python loads them without comparing them to the source. Normal imports
    never write these; a build step did, and every later edit to the source is silently ignored."""
    found = []
    for src in _py_files(root):
        cache = src.parent / "__pycache__"
        if not cache.is_dir():
            continue
        for pyc in cache.glob(f"{src.stem}.*.pyc"):
            try:
                with pyc.open("rb") as fh:
                    header = fh.read(16)
                newer = src.stat().st_mtime > pyc.stat().st_mtime  # a broken symlink raises here
            except OSError:
                continue
            flags = int.from_bytes(header[4:8], "little") if len(header) >= 8 else 0  # PEP 552
            if flags & 0b01 and not flags & 0b10:  # hash-based, check_source off
                newer = " The source has been edited since." if newer else ""
                found.append(f"`{pyc.relative_to(root)}` is an unchecked-hash .pyc: Python runs it without "
                             f"checking `{src.relative_to(root)}`, so edits to that file have no effect until "
                             f"the .pyc is deleted.{newer}")
    return found[:5]


def _run(cmd: list[str], cwd: Path) -> str:
    try:
        p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=3)
        return p.stdout.rstrip()
    except (OSError, subprocess.SubprocessError):
        return ""


def environment(root: Path) -> list[str]:
    lines = []
    for exe in ("python", "python3", "pytest"):
        lines.append(f"`{exe}` -> {shutil.which(exe) or 'not on PATH'}")
    for venv in (".venv", "venv"):
        local = root / venv / "bin"
        if local.is_dir():
            found = shutil.which("python") or shutil.which("python3")
            # compare directories: /tmp vs /private/tmp, and a venv's python is a symlink out of the venv
            on_path = bool(found) and Path(found).parent.resolve() == local.resolve()
            lines.append(f"project venv `{venv}/` exists; {'it is' if on_path else 'it is NOT'} the `python` on PATH")
    return lines


def build_brief(project_dir: str | Path, failure_output: str, *, files: list[str] | None = None,
                passed: int | None = None, total: int | None = None, cycles: int | None = None,
                command: str | None = None, repeats: int | None = None, intro: str | None = None) -> dict:
    """The brief as data plus `text`, ready to hand to the model."""
    root = Path(project_dir or ".").resolve()
    tests = []
    for f, name in failing_tests(failure_output or ""):
        src = find_test_source(root, f, name)
        tests.append({"test": name, "file": src[0] if src else f, "source": src[1] if src else None})
    files = [str(Path(f).relative_to(root)) if Path(f).is_absolute() and Path(f).is_relative_to(root) else f
             for f in (files or [])]
    data = {
        "project_dir": str(root),
        "failing_tests": tests,
        "assertions": assertion_lines(failure_output or ""),
        "failing_cases": failing_cases(failure_output or ""),
        "git_diff_stat": _run(["git", "diff", "--stat"], root)[-1500:],
        "environment": environment(root),
        "stale_bytecode": stale_bytecode(root),
    }
    data["data_files"] = data_files(root, tests)
    many = len(data["failing_cases"]) >= 3
    rule_hint = (" Look at all the failing cases together and work out the one rule that explains every "
                 "expected value, instead of patching one case at a time.") if many else ""
    if files and cycles:
        head = (f"Stop patching {', '.join(f'`{f}`' for f in files)}. Your last {cycles} edits did not move "
                f"the passing tests ({passed}/{total}). Here is the failing test assertion and the environment "
                "state, read fresh from disk: diagnose the mismatch before editing again." + rule_hint)
    elif repeats:
        head = (f"Stop retrying{f' `{command}`' if command else ''}: it failed the same way {repeats} times. "
                "Here is the failing test assertion and the environment state, read fresh from disk: diagnose "
                "the mismatch before editing again.")
    else:
        head = ("Fresh-eyes brief: the latest failure and the environment, read fresh from disk. Diagnose from "
                "these facts, not from the conversation so far.")
    if intro:
        head = intro
    parts = [head]
    if data["stale_bytecode"]:
        parts.append("Stale bytecode:\n" + "\n".join(f"- {s}" for s in data["stale_bytecode"]))
    for t in tests[:1] if data["failing_cases"] and len(tests) > 1 else tests:
        if t["source"]:
            parts.append(f"Failing test `{t['test']}` ({t['file']}):\n```python\n{t['source']}\n```")
        else:
            parts.append(f"Failing test `{t['test']}` (source not found under {root.name}/)")
    if data["failing_cases"]:
        parts.append("Failing cases (got vs expected):\n" + "\n".join(f"  {c}" for c in data["failing_cases"]))
    elif data["assertions"]:
        parts.append("Assertions:\n" + "\n".join(f"  {a}" for a in data["assertions"]))
    if data["data_files"]:
        parts.append("Test data:\n" + "\n".join(f"- {d}" for d in data["data_files"]))
    parts.append("Changed so far (git diff --stat):\n" + (data["git_diff_stat"] or "  (nothing, or not a git repo)"))
    parts.append("Environment:\n" + "\n".join(f"- {e}" for e in data["environment"]))
    data["text"] = "\n\n".join(parts)[:4000]
    data["instruction"] = head
    return data
