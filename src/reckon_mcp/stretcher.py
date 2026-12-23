"""The Rate-Limit Stretcher: run one bounded sub-task on a cheaper model, watch it, and hand it back if it stalls.

    stretch(task, cwd, verify="pytest -q tests/test_cart.py") -> dict

  1. router.py picks the starting model. Opus-tier work isn't delegated at all.
  2. A headless Claude Code worker (`claude -p`) runs in the same checkout, with a short tool list, no MCP servers
     (so it can't delegate again), and turn, budget and time caps. Permissions are never bypassed.
  3. The worker is stopped, and the task handed back, on any of: two flat edit-test cycles, an edit that was rolled
     back, a reported ambiguity, a cap (turns, dollars, time or prompt size), an edit to an existing test, or a
     final check that doesn't pass.
  4. The check is run here, not by the worker, so "solved" never rests on the worker's word.
  5. The finished diff is scanned for security-sensitive lines (scan_diff). A hit turns "solved" into "needs_review",
     and the saving isn't counted: a passing test says nothing about `verify=False`.

On a hand-back the files stay as the worker left them, unless the caller asked for them to be put back
(restore_on_handback). Either way the result carries the diff, the reason, and a git tree holding the state from
before (`git restore --source=<tree> -- <path>` undoes a file). Snapshots use their own index, so the user's staging
area, stash and branches aren't touched.

Savings are an estimate: the worker's own tokens at the baseline model's list price, times CALIBRATION. The baseline
model never ran, so its real cost isn't known. A hand-back counts as a loss of what the worker spent.
"""
from __future__ import annotations

import atexit
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import delegations
from .delegations import usd as _usd
from .hooks import connect, state_dir
from .ledger import Trajectory, _result_text, classify, default_transcript_dir, parse_records, parse_transcript
from .plateau import EDIT_TOOLS, PlateauTracker, edited_path, is_test_file
from .pricing import LONG_PROMPT, lookup, usage_cost_usd
from .router import MODEL, TierDecision, classify_task_tier

try:
    import fcntl
except ImportError:  # Windows: the rest of the server must still load
    fcntl = None  # type: ignore[assignment]

FLAT_CYCLES = 2  # stricter than the breaker's 3: handing back early only costs money
CONTEXT_SHARE = 0.85  # of the prompt size where a model's long-prompt rate starts (Haiku 5.5: 85,000 of 100,000)
CHARS_PER_TOKEN = 3  # low for code, so that a tool result's size is over- and not underestimated
# Workers' tokens at Opus prices came to $34.76 against a real $27.99 on 40 tasks, and to $12.06 against $15.64 on 29
# others. 1.00 is within 25% on both; a factor fitted to either set isn't. See the Stretcher protocol, amendment 8.
# On 3 tasks it wasn't fitted to, 1.00 was 53% too high: evals/results/delegation_probe2_2026-12-22.
CALIBRATION = 1.00
BLOCKED = "STRETCH_BLOCKED:"
BASELINE = MODEL["opus"]
WORKER_ENV = "RECKON_STRETCH_WORKER"
CHECK_TIMEOUT_S = 600
GRACE_S = 5.0  # for a process group to end by itself before it's killed
MAX_UNTRACKED_MB = 50
DIFF_CHARS = 20_000
MAX_FLAGS = 30  # shown; all of them count
NEXT = {
    "solved": "The check passed. Inspect the diff (`git diff`) once to confirm that the patch is clean and minimal, "
              "then conclude. Do not rewrite a passing fix, and do not run the entire test suite, unless the diff "
              "shows a concrete defect.",
    "needs_review": "The patch has security-sensitive lines, in `flags`. Judge each one: keep it if it's right, and "
                    "fix only what's wrong. Tell the user what was flagged. That nothing else is flagged doesn't "
                    "make it safe.",
    "unverified": "Nothing checked this. Review the diff and test it before you build on it.",
}

SLOW_SUITE_GUARDRAIL = ("Run only the tests that cover what you change, by file or by name. Don't run the full "
                        "test suite.")
SYSTEM = f"""You are working on one bounded task for another engineer, who will check the result.
- {SLOW_SUITE_GUARDRAIL}
- Don't edit existing tests.
- Stay inside the task: no refactoring, renaming or clean-up that it doesn't ask for.
- If the task is ambiguous, needs a design decision, or turns out larger than described, stop. Don't guess. End \
your reply with one line: {BLOCKED} <what you need to know>
- When it's done, say in at most three sentences what you changed."""

ALLOWED = ["Read", "Grep", "Glob", "Edit(*)", "Write(*)", "Bash(pytest:*)", "Bash(python -m pytest:*)",
           "Bash(python3 -m pytest:*)", "Bash(git status:*)", "Bash(git diff:*)", "Bash(git log:*)",
           "Bash(git show:*)", "Bash(git blame:*)"]
DENIED = ["Edit(.claude/**)", "Edit(.mcp.json)", "Edit(CLAUDE.md)", "Bash(git commit:*)", "Bash(git push:*)",
          "Bash(git checkout:*)", "Bash(git reset:*)", "Bash(git stash:*)",
          "Agent", "Workflow", "ScheduleWakeup"]  # a worker's own subagents would run unwatched


class StretchError(ValueError):
    """The task can't be delegated as asked. Nothing was run."""


@dataclass
class Limits:
    turns: int = 40
    usd: float = 0.50
    wall_s: float = 900


# ---------------------------------------------------------------- the check


_RUNNERS = {"pytest", "py.test", "tox", "nox", "ruff", "mypy", "pyright", "flake8", "pylint", "eslint", "tsc", "jest",
            "vitest", "rspec", "phpunit", "runtests.py", "test"}
_SUBCOMMANDS = {"npm": {"test", "run"}, "pnpm": {"test", "run"}, "yarn": {"test", "run"}, "bun": {"test", "run"},
                "cargo": {"test", "check", "clippy"}, "go": {"test", "vet"}, "make": {"test", "check", "lint"},
                "mix": {"test"}, "dotnet": {"test"}, "mvn": {"test"}, "gradle": {"test", "check"},
                "gradlew": {"test", "check"}}
_MODULES = {"pytest", "unittest", "ruff", "mypy", "flake8", "pylint", "pyright", "tox", "nox"}


def parse_check(command: str) -> list[str]:
    """argv for a test, lint or type-check command. Anything else is refused: this server runs it itself, with
    no shell, so it must not become a way around the user's Bash permissions."""
    if re.search(r"[;&|<>`\n]|\$\(", command):
        raise StretchError("verify_command must be one plain command: no pipes, redirects, `&&` or `$(…)`")
    try:
        argv = shlex.split(command)
    except ValueError as e:
        raise StretchError(f"verify_command can't be parsed: {e}") from None
    rest = argv[2:] if argv[:2] in (["uv", "run"], ["poetry", "run"], ["pipenv", "run"]) else argv
    rest = rest[1:] if rest[:1] == ["npx"] else rest
    head = os.path.basename(rest[0]) if rest else ""
    ok = head in _RUNNERS or (len(rest) > 1 and rest[1] in _SUBCOMMANDS.get(head, ()))
    if re.fullmatch(r"python[\d.]*", head) and len(rest) > 1:
        ok = (rest[1] == "-m" and len(rest) > 2 and rest[2] in _MODULES) or \
            os.path.basename(rest[1]) in ("runtests.py", "test") or \
            (os.path.basename(rest[1]) == "manage.py" and rest[2:3] == ["test"])
    if not ok:
        raise StretchError(f"verify_command must be a test, lint or type-check command, not {command[:80]!r}")
    return argv


def command_check(argv: list[str], cwd: Path, timeout: float = CHECK_TIMEOUT_S,
                  cancel: threading.Event | None = None) -> tuple[bool, str]:
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    with tempfile.TemporaryFile("w+", errors="replace") as out:
        try:
            p = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=out,
                                 stderr=subprocess.STDOUT, start_new_session=True)
        except OSError as e:
            return False, f"the check couldn't start: {e}"
        _LIVE.add(p)
        why, end = "", time.monotonic() + timeout
        try:
            while p.poll() is None and not why:
                if cancel is not None and cancel.is_set():
                    why = "the check was cancelled"
                elif time.monotonic() > end:
                    why = f"the check didn't finish within {timeout:.0f} s"
                else:
                    time.sleep(0.05)
        finally:
            _kill_group(p)
            p.wait()
            _LIVE.discard(p)
        out.seek(0)
        text = out.read()
    return (False, why) if why else (p.returncode == 0, text)


# ---------------------------------------------------------------- git


def _git(cwd: Path, *args: str, env: dict | None = None) -> str:
    p = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, errors="replace")
    if p.returncode:
        raise StretchError(f"git {args[0]} failed: {p.stderr.strip()[:300]}")
    return p.stdout


def toplevel(cwd: Path) -> Path:
    try:
        return Path(_git(cwd, "rev-parse", "--show-toplevel").strip())
    except (StretchError, OSError):
        raise StretchError(f"{cwd} isn't in a git repository; without one, the worker's changes can't be shown "
                           "or undone") from None


def snapshot(top: Path, max_untracked_mb: float | None = MAX_UNTRACKED_MB) -> str:
    """A git tree of the working files (staged, unstaged and untracked, not ignored), written with a private index."""
    untracked = [top / f for f in _git(top, "ls-files", "-oz", "--exclude-standard").split("\0") if f]
    mb = sum(f.lstat().st_size for f in untracked if f.is_symlink() or f.exists()) / 1e6
    if max_untracked_mb is not None and mb > max_untracked_mb:
        raise StretchError(f"{mb:.0f} MB of untracked files would be copied into git; add them to .gitignore first")
    with tempfile.TemporaryDirectory() as tmp:
        index = Path(tmp) / "index"
        real = top / _git(top, "rev-parse", "--git-path", "index").strip()
        if real.is_file():
            shutil.copy2(real, index)  # keeps git's stat cache, so a large repo isn't re-read
        env = {**os.environ, "GIT_INDEX_FILE": str(index)}
        _git(top, "add", "-A", env=env)
        return _git(top, "write-tree", env=env).strip()


def diff(top: Path, before: str, after: str) -> str:
    # the prefixes are fixed because scan_diff reads the file names, and the user's git settings can change them
    return _git(top, "diff", "--no-ext-diff", "--no-color", "--src-prefix=a/", "--dst-prefix=b/", before, after)


def restore(top: Path, before: str, after: str) -> None:
    """Undo what changed between two snapshots, in the working files only. Files the worker added are removed; the
    `after` tree still holds them."""
    fields = _git(top, "diff", "--no-renames", "--name-status", "-z", before, after).split("\0")
    changed = list(zip(fields[::2], fields[1::2], strict=False))
    added = [f for status, f in changed if status == "A"]
    others = [f for status, f in changed if status != "A"]
    for f in added:
        (top / f).unlink(missing_ok=True)
        for d in (top / f).parents:  # and the folders it made for them
            if d == top or any(d.iterdir()):
                break
            d.rmdir()
    for i in range(0, len(others), 200):
        _git(top, "restore", f"--source={before}", "--worktree", "--", *others[i:i + 200],
             env={**os.environ, "GIT_LITERAL_PATHSPECS": "1"})


def is_existing_test(rel: str, existing: set[str]) -> bool:
    """A test that was there before. A package that is merely called `test` (django/test/client.py) isn't one."""
    if rel not in existing or not is_test_file(rel):
        return False
    return bool(re.search(r"(?:^|/)tests/|^test/", rel)) or is_test_file(os.path.basename(rel))


# ---------------------------------------------------------------- watching a worker


def context_limit(model: str) -> int:
    """The prompt size at which a worker on this model is handed back. 0 when the model has one rate for any size."""
    p = lookup(model)
    limit, _ = LONG_PROMPT.get(p.model if p else model, (0, 1.0))
    return int(limit * CONTEXT_SHARE)


@dataclass
class Watcher:
    """Reads the worker's stream and says when to stop it. Uses only what is visible while it runs."""
    root: Path
    protected: Callable[[str], bool] = lambda rel: False
    flat_cycles: int = FLAT_CYCLES
    max_context: int = 0  # prompt tokens; 0 is no limit
    records: list[dict] = field(default_factory=list)
    tracker: PlateauTracker = field(init=False)
    _seen: set = field(default_factory=set)
    _response: str = ""  # id of the latest response, the prompt it was sent, and what has been added since
    _prompt: int = 0
    _added_chars: int = 0

    def __post_init__(self) -> None:
        self.tracker = PlateauTracker(root=str(self.root))

    def see(self, ev: dict) -> tuple[str, str] | None:
        if ev.get("parent_tool_use_id") or ev.get("type") not in ("assistant", "user"):
            return None
        rec = {**ev, "toolUseResult": ev.get("toolUseResult") or ev.get("tool_use_result")}
        self.records.append(rec)
        content = (ev.get("message") or {}).get("content")
        blocks = [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []
        self._measure(ev["message"] if isinstance(ev.get("message"), dict) else {})
        if ev["type"] == "assistant":
            said = "\n".join(str(b.get("text", "")) for b in blocks if b.get("type") == "text")
            return ("ambiguity", asked) if (asked := blocked_reason(said)) else None
        results = {b.get("tool_use_id"): _result_text(b.get("content")) for b in blocks
                   if b.get("type") == "tool_result"}
        if not results:
            return None
        traj = parse_records(self.records)
        for c in traj.calls:
            if c.id not in results or c.id in self._seen:
                continue
            self._seen.add(c.id)
            path = edited_path(c.name, c.input) if c.name in EDIT_TOOLS and not c.is_error else ""
            if path and self.protected(relative(path, self.root)):
                return "test_edit", f"it edited an existing test, {relative(path, self.root)}"
            if not c.refused:
                self.tracker.observe(c.name, c.input, results[c.id], c.is_error, c.index)
            if self.tracker.flat >= self.flat_cycles:
                t = self.tracker
                return "trajectory_plateau", (f"{t.flat} edit-test cycles in a row on {', '.join(t.files)} without "
                                              f"more tests passing (still {t.last_passed} of {t.last_total})")
        for lp in classify(traj):
            if lp.kind == "edit_rollback":
                return "edit_rollback", f"an edit to {relative(lp.signature, self.root)} was rolled back"
        # only here, after a tool result, is another request sure to follow; a worker that has finished isn't stopped
        if self.max_context and (size := self.next_prompt()) >= self.max_context:
            return "context_cap", (f"its next prompt would be about {size:,} tokens, close to the size where this "
                                   "model's higher long-prompt price starts")
        return None

    def _measure(self, message: dict) -> None:
        usage = message.get("usage")
        if message.get("role") != "user" and isinstance(usage, dict):
            size = sum(int(usage.get(k) or 0) for k in
                       ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
            if message.get("id") != self._response or size != self._prompt:
                self._response, self._prompt, self._added_chars = str(message.get("id")), size, 0
        content = message.get("content")
        for b in content if isinstance(content, list) else []:
            if isinstance(b, dict):  # images are left out: their base64 says nothing about their tokens
                self._added_chars += len(_result_text(b.get("content"))) if b.get("type") == "tool_result" else \
                    len(json.dumps(b.get("input") or b.get("text") or b.get("thinking") or "", ensure_ascii=False))

    def next_prompt(self) -> int:
        """Tokens in the next request: the last prompt as billed, plus an estimate of what has been added since."""
        return self._prompt + self._added_chars // CHARS_PER_TOKEN


def blocked_reason(text: str) -> str | None:
    m = re.search(rf"^\s*[*`]*{re.escape(BLOCKED)}[*`]*\s*(.*)$", text or "", re.M)
    return (m.group(1).strip().strip("*`") or "no reason given") if m else None


def relative(path: str, root: Path) -> str:
    real, base = os.path.realpath(root / path), os.path.realpath(root)
    return os.path.relpath(real, base) if real.startswith(base + os.sep) else path


# ---------------------------------------------------------------- running a worker


@dataclass
class WorkerRun:
    session_id: str
    model: str
    stop: str = ""  # "" when it finished by itself, else a reason code
    detail: str = ""
    text: str = ""  # its last message
    turns: int = 0
    wall_s: float = 0.0
    cost_usd: float = 0.0
    cost_source: str = ""  # "claude_code" or "transcript" (a stopped worker reports no cost)
    usage: list[tuple[str | None, dict]] = field(default_factory=list)  # (model, usage) per response

    def priced_at(self, model: str) -> float:
        return sum(usage_cost_usd(model, u) or 0.0 for _, u in self.usage)

    def new_tokens(self) -> int:
        """Input, cache-write and output tokens. Cache reads are left out: they repeat the same context each turn."""
        keys = ("input_tokens", "cache_creation_input_tokens", "output_tokens")
        return sum(int(u.get(k) or 0) for _, u in self.usage for k in keys)


_LIVE: set[subprocess.Popen] = set()  # started here and still running


def stop_all() -> None:
    """For when this process is going away: a worker must not go on editing and spending without its watcher."""
    live = list(_LIVE)
    for p in live:
        _signal_group(p, signal.SIGTERM)  # a worker ends its own commands, which run in groups of their own
    for p in live:
        _end_group(p)


atexit.register(stop_all)


def transcripts_of(session_id: str) -> list[Path]:
    root = default_transcript_dir()
    main = next(iter(root.glob(f"*/{session_id}.jsonl")), None)
    if main is None:
        return []
    return [main, *sorted((main.parent / session_id / "subagents").glob("**/*.jsonl"))]


_CAPS = {"error_max_turns": ("turn_cap", "it used all its turns"),
         "error_max_budget_usd": ("budget_cap", "it used all its budget")}


def run_worker(prompt: str, cwd: Path, model: str, limits: Limits, *, allowed: list[str], denied: list[str],
               system: str | None = None, watcher: Watcher | None = None, env: dict | None = None,
               session_id: str | None = None, extra_args: list[str] | None = None,
               cancel: threading.Event | None = None,
               progress: Callable[[int, str], None] | None = None) -> WorkerRun:
    """One headless Claude Code session, read as it goes. With a watcher it can be stopped part-way."""
    sid = session_id or str(uuid.uuid4())
    run = WorkerRun(session_id=sid, model=model)
    exe = os.environ.get("RECKON_CLAUDE_BIN") or shutil.which("claude")
    if not exe:
        raise StretchError("the `claude` command isn't on PATH")
    cmd = [exe, "-p", prompt, "--model", model, "--session-id", sid, "--max-turns", str(limits.turns),
           "--max-budget-usd", f"{limits.usd:g}", "--output-format", "stream-json", "--verbose",
           "--permission-prompts", "none", *(extra_args or []),
           *(["--append-system-prompt", system] if system else []),
           "--allowedTools", *allowed, "--disallowedTools", *denied]
    t0 = time.monotonic()
    result: dict = {}
    calls = 0
    with tempfile.TemporaryFile("w+", errors="replace") as err:
        proc = subprocess.Popen(cmd, cwd=cwd, env={**os.environ, **(env or {})}, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=err, text=True, errors="replace",
                                start_new_session=True)
        _LIVE.add(proc)
        done = threading.Event()

        def guard() -> None:  # the caps that hold even when the worker prints nothing
            while not done.wait(0.25):
                if cancel is not None and cancel.is_set():
                    run.stop, run.detail = "cancelled", "the caller cancelled it"
                elif time.monotonic() - t0 > limits.wall_s:
                    run.stop, run.detail = "time_cap", f"it ran longer than {limits.wall_s / 60:.0f} minutes"
                else:
                    continue
                _stop(proc)
                return

        threading.Thread(target=guard, daemon=True).start()
        try:
            for line in proc.stdout:  # type: ignore[union-attr]
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(ev, dict):
                    continue
                if ev.get("type") == "result":
                    result = ev
                if run.stop:
                    continue  # drain what is left
                if progress and ev.get("type") == "assistant":
                    for b in (ev.get("message") or {}).get("content") or []:
                        if isinstance(b, dict) and b.get("type") == "tool_use":
                            calls += 1
                            progress(calls, str(b.get("name", "")))
                if watcher and (hit := watcher.see(ev)):
                    run.stop, run.detail = hit
                    _stop(proc)
            code = proc.wait()
        finally:
            done.set()
            if proc.poll() is None:
                _stop(proc)
            _end_group(proc)  # anything it left running in the background
            _LIVE.discard(proc)
            proc.stdout.close()  # type: ignore[union-attr]
        err.seek(0)
        stderr = err.read()[-600:]
    run.wall_s = round(time.monotonic() - t0, 1)
    run.text = str(result.get("result") or "")
    if not run.stop:
        subtype = str(result.get("subtype") or "")
        if subtype in _CAPS:
            run.stop, run.detail = _CAPS[subtype]
        elif not result or result.get("is_error") or subtype != "success":
            why = run.text or "; ".join(map(str, result.get("errors") or [])) or stderr.strip() or f"exit code {code}"
            run.stop, run.detail = "worker_error", why[:400]
        elif asked := blocked_reason(run.text):
            run.stop, run.detail = "ambiguity", asked
    _account(run, result, watcher)
    return run


def _stop(proc: subprocess.Popen) -> None:
    """SIGTERM lets Claude Code end its own running command; the whole group is killed if it doesn't exit."""
    try:
        proc.send_signal(signal.SIGTERM)
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass
    _end_group(proc)


def _signal_group(proc: subprocess.Popen, sig: int) -> bool:
    try:
        os.killpg(proc.pid, sig)
        return True
    except (ProcessLookupError, PermissionError):  # macOS says "permission" for a group of finished processes
        return False


def _end_group(proc: subprocess.Popen, grace: float = GRACE_S) -> None:
    """Ask first: an MCP server in the group may have a worker of its own to stop. Then kill."""
    end = time.monotonic() + grace
    alive = _signal_group(proc, signal.SIGTERM)
    while alive and time.monotonic() < end:
        time.sleep(0.05)
        proc.poll()
        alive = _signal_group(proc, 0)
    if alive:
        _kill_group(proc)


def _kill_group(proc: subprocess.Popen) -> None:
    _signal_group(proc, signal.SIGKILL)


def _account(run: WorkerRun, result: dict, watcher: Watcher | None) -> None:
    trajs: list[Trajectory] = []
    for p in transcripts_of(run.session_id):
        try:
            trajs.append(parse_transcript(p))
        except OSError:
            continue
    if not trajs and watcher:
        trajs = [parse_records(watcher.records)]
    turns = [t for tr in trajs for t in tr.turns]
    run.usage = [(t.model, t.usage) for t in turns if t.usage]
    run.turns = int(result.get("num_turns") or 0) or (len(trajs[0].turns) if trajs else 0)
    if isinstance(result.get("total_cost_usd"), int | float):
        run.cost_usd, run.cost_source = float(result["total_cost_usd"]), "claude_code"
    else:
        run.cost_usd, run.cost_source = sum(t.cost_usd or 0.0 for t in turns), "transcript"


# ---------------------------------------------------------------- scanning the finished diff


@dataclass
class Flag:
    """One changed line that a person or the main model should judge before the work is accepted."""
    rule: str
    reason: str
    file: str
    line: int  # in the new file, or in the old one for a removed line
    text: str  # with its leading + or -


@dataclass
class _Side:
    """One side of a hunk: the lines of the file as they are after the change, or as they were before it."""
    lines: list[tuple[int, str, bool]] = field(default_factory=list)  # (number, text, was it changed?)


_PROSE = re.compile(r"\.(?:md|rst|txt|adoc|po|pot)$|(?:^|/)(?:LICENSE|AUTHORS|CHANGES|CHANGELOG)$", re.I)
_COMMENT = re.compile(r"^\s*(?:#|//|/\*|\*[\s/])")
_ARGS = r"\((?:[^()]|\([^()]*\))*\)"  # a call's arguments, over as many lines as they take
_SQL = (r"\s*(?:(?-i:SELECT)\s[^\"']{1,300}?\sFROM\s|SELECT\s+[\w.*]+(?:\s*,\s*[\w.*]+)*\s+FROM\s"  # not English prose
        r"|INSERT\s+INTO\s|UPDATE\s+\S+\s+SET\s|DELETE\s+FROM\s|DROP\s+TABLE\s|ALTER\s+TABLE\s)")
_QUOTE = r"\"\"\"|'''|[\"']"
_BODY = r"(?:(?!(?P=q)).)*?"  # the rest of a string that began with the quote q
_NEXT = rf"(?:\s*(?P=q){_BODY}(?P=q))*\s*"  # strings written right after it, which Python joins
_SECRETISH = r"(?:hexdigest\(\)|\w*(?:hmac|digest|csrf_?token|api_?key|password_hash)\w*" \
             r"|(?:expected|received|provided|computed|request|header)_?sig(?:nature)?)"

# (rule, what to tell the reviewer, pattern). Precise on purpose: a false alarm costs a review and the saving.
_SENSITIVE: list[tuple[str, str, re.Pattern]] = [
    ("tls_verification", "turns off certificate or host name checks", re.compile(
        r"\bverify(?:_ssl|_certs)?\s*=\s*False\b|\b_create_unverified_context\b|\bCERT_NONE\b"
        r"|\bcheck_hostname\s*=\s*False\b|\brejectUnauthorized\s*:\s*false\b|\bInsecureSkipVerify\s*:\s*true\b")),
    ("unpickling", "loading a pickle can run code hidden in the data", re.compile(
        r"\b(?:c?[pP]ickle|_pickle|cloudpickle|dill|marshal)\.(?:loads?|Unpickler)\b"
        r"|\bfrom\s+(?:c?[pP]ickle|_pickle|cloudpickle|dill|marshal)\s+import\s[^\n]*\b(?:loads?|Unpickler)\b")),
    ("unsafe_yaml", "yaml.load without a safe loader can build any Python object", re.compile(
        rf"\byaml\.load(?:_all)?\s*(?!\((?:[^()]|{_ARGS})*SafeLoader)(?:{_ARGS}|\()|\byaml\.unsafe_load(?:_all)?\b")),
    ("shell_command", "runs a command through a shell", re.compile(
        r"\bshell\s*=\s*True\b|\bos\.(?:system|popen)\s*\(|\bcreate_subprocess_shell\s*\(")),
    ("raw_sql", "builds SQL by putting values into the text", re.compile(
        rf"\b(?:f|rf|fr)(?P<q>{_QUOTE}){_SQL}{_BODY}\{{", re.I | re.S)),
    ("raw_sql", "builds SQL by putting values into the text", re.compile(
        rf"(?P<q>{_QUOTE}){_SQL}{_BODY}(?P=q){_NEXT}(?:%\s*[\w(]|\+\s*\w|\.format\s*\(|(?:f|rf|fr)(?P=q){_BODY}\{{)",
        re.I | re.S)),
    ("cookie_flags", "sends a cookie without its Secure or HttpOnly protection", re.compile(
        r"\b(?:http_?only|secure)\s*[=:]\s*false\b|\b\w+_COOKIE_(?:SECURE|HTTPONLY)\s*=\s*False\b", re.I)),
    ("secret_comparison", "compares a secret with == or !=, which leaks it through timing; use hmac.compare_digest",
     re.compile(rf"\b{_SECRETISH}\s*[!=]=(?!\s*(?:None|\d|[\"']{{2}}))|[!=]=\s*(?:\w+\.)*{_SECRETISH}", re.I)),
    ("access_control", "changes who is allowed in", re.compile(
        r"@(?:\w+\.)*(?:login_required|permission_required|user_passes_test|staff_member_required|csrf_exempt"
        r"|csrf_protect|requires_auth|roles_required)\b|\b(?:permission_classes|authentication_classes)\s*="
        r"|\.(?:has_perms?|has_object_permission|has_module_perms)\s*\(|\b(?:IsAuthenticated|IsAdminUser|AllowAny)\b"
        r"|\bif\b[^\n]*\.is_(?:authenticated|superuser|staff)\b"
        r"|[\"'][\w.]*(?:Authentication|Csrf|Session|Security)\w*Middleware[\"']")),
]
# a protection that was there before and isn't any more
_PROTECTION: list[tuple[str, str, re.Pattern]] = [
    ("access_control", "removes a permission or login check", _SENSITIVE[-1][2]),
    ("cookie_flags", "removes a cookie's Secure or HttpOnly protection", re.compile(
        r"\b(?:http_?only|secure)\s*[=:]\s*true\b|\b\w+_COOKIE_(?:SECURE|HTTPONLY)\s*=\s*True\b", re.I)),
    ("secret_comparison", "removes a constant-time comparison", re.compile(r"\bcompare_digest\s*\(")),
]
_ACCESS_PATH = re.compile(
    r"(?:^|/)(?:middleware/[^/]*(?:auth|permission|csrf|session|security)[^/]*"
    r"|[^/]*(?:auth|permission|csrf|session|security)[^/]*/middleware|[^/]*(?:auth|permission|csrf)\w*_middleware"
    r"|permissions|authorization|authentication)\.\w+$", re.I)


def _hunks(patch: str) -> list[tuple[str, _Side, _Side]]:
    """(file, before, after) per hunk. The counts in @@ say where a hunk ends, so a changed line that itself starts
    with +++ or --- isn't taken for a header."""
    out: list[tuple[str, _Side, _Side]] = []
    old_file = file = ""
    a = b = left_a = left_b = 0
    for line in patch.split("\n"):
        if left_a > 0 or left_b > 0:
            _, old, new = out[-1]
            mark, text = line[:1], line[1:]
            if mark == "\\":
                continue
            if mark != "+":
                old.lines.append((a, text, mark == "-"))
                a, left_a = a + 1, left_a - 1
            if mark != "-":
                new.lines.append((b, text, mark == "+"))
                b, left_b = b + 1, left_b - 1
        elif m := re.match(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", line):
            a, left_a, b, left_b = (int(x) if x is not None else 1 for x in m.groups())
            out.append((file, _Side(), _Side()))
        elif line.startswith("--- "):
            old_file = _name(line[4:])
        elif line.startswith("+++ "):
            file = _name(line[4:]) or old_file  # a deleted file keeps its old name
    return out


def _name(raw: str) -> str:
    raw = raw.rstrip("\t\r").strip('"')
    return "" if raw == "/dev/null" else raw[2:]


def _hits(side: _Side, pattern: re.Pattern) -> list[tuple[int, str]]:
    """The first changed line of each match. Unchanged lines are read too, so a call split over lines is seen whole;
    comments aren't."""
    text, starts = "", []
    for _, line, _ in side.lines:
        starts.append(len(text))
        text += (" " * len(line) if _COMMENT.match(line) else line) + "\n"
    out = []
    for m in pattern.finditer(text):
        for (n, line, changed), start in zip(side.lines, starts, strict=True):
            if changed and start < m.end() and start + len(line) >= m.start() and line.strip():
                out.append((n, line))
                break
    return out


def scan_diff(patch: str) -> list[Flag]:
    """Security-sensitive lines in a finished diff, by fixed rules. Tests and prose are skipped. It finds known shapes
    only: a clean result doesn't make a patch safe."""
    flags: list[Flag] = []
    seen: set[tuple[str, str, int, str]] = set()

    def add(rule: str, reason: str, file: str, n: int, text: str) -> None:
        if (key := (rule, file, n, text[:1])) not in seen:
            seen.add(key)
            flags.append(Flag(rule, reason, file, n, text[:300]))

    gone: dict[tuple[str, int], list[tuple[int, str]]] = {}
    kept: dict[tuple[str, int], int] = {}
    for file, old, new in _hunks(patch):
        if _PROSE.search(file) or is_existing_test(file, {file}):
            continue
        for rule, reason, pattern in _SENSITIVE:
            for n, line in _hits(new, pattern):
                add(rule, reason, file, n, "+" + line)
        for k, (_, _, pattern) in enumerate(_PROTECTION):
            gone.setdefault((file, k), []).extend(_hits(old, pattern))
            kept[file, k] = kept.get((file, k), 0) + len(_hits(new, pattern))
        if _ACCESS_PATH.search(file):
            sign, n, line = next(((s, n, t) for s, side in (("+", new), ("-", old)) for n, t, c in side.lines
                                  if c and t.strip() and not _COMMENT.match(t)), ("", 0, ""))
            if sign:
                add("access_control", "edits a file that decides who is allowed in", file, n, sign + line)
    for (file, k), lines in gone.items():
        if len(lines) > kept[file, k]:  # moved or reworded checks are still there
            for n, line in lines:
                add(*_PROTECTION[k][:2], file, n, "-" + line)
    return flags


# ---------------------------------------------------------------- one delegation


REASONS = {"trajectory_plateau", "edit_rollback", "ambiguity", "turn_cap", "budget_cap", "time_cap", "context_cap",
           "test_edit", "check_failed", "worker_error", "cancelled"}


@dataclass
class Attempt:
    """What a worker did with the task, before anyone decides what happens next."""
    status: str  # "solved", "needs_review", "unverified" (no check was given) or "escalate"
    reason: str  # one of REASONS when it escalates, the scanner's rules when it needs a review
    detail: str
    run: WorkerRun
    before: str
    diff: str
    check_output: str = ""
    restored: bool = False  # the working files were put back as they were
    flags: list[Flag] = field(default_factory=list)


def attempt(task: str, cwd: Path, model: str, limits: Limits, check: Callable[[], tuple[bool, str]] | None, *,
            allowed: list[str], denied: list[str], may_edit_tests: bool = False, env: dict | None = None,
            session_id: str | None = None, cancel: threading.Event | None = None,
            progress: Callable[[int, str], None] | None = None, restore_on_handback: bool = False) -> Attempt:
    """Snapshot, run the worker, stop it on a trigger, then run the check. Shared by the tool and by the A/B."""
    top = toplevel(cwd)
    before = snapshot(top)
    existing = set(_git(top, "ls-tree", "-rz", "--name-only", before).split("\0"))

    def protected(rel: str) -> bool:
        return not may_edit_tests and is_existing_test(rel, existing)

    run = run_worker(task, cwd, model, limits, allowed=allowed, denied=denied, system=SYSTEM,
                     watcher=Watcher(top, protected, max_context=context_limit(model)),
                     env={**(env or {}), WORKER_ENV: "1"}, session_id=session_id,
                     extra_args=["--strict-mcp-config"], cancel=cancel, progress=progress)
    after = snapshot(top, None)  # the work is done and paid for: never lose it to the size limit
    changed = [f for f in _git(top, "diff", "--name-only", "-z", before, after).split("\0") if f]
    out = Attempt("escalate", run.stop, run.detail, run, before, diff(top, before, after))
    _judge(out, [f for f in changed if protected(f)], check, cancel)
    if out.status == "escalate" and restore_on_handback:
        restore(top, before, after)
        out.restored = True
    return out


def _judge(out: Attempt, edited: list[str], check: Callable[[], tuple[bool, str]] | None,
           cancel: threading.Event | None) -> None:
    if out.run.stop:
        return
    if edited:  # also catches edits made through Bash
        out.reason, out.detail = "test_edit", f"it edited an existing test, {edited[0]}"
        return
    if check is None:
        out.status = "unverified"
        return
    ok, out.check_output = check()
    if ok:
        out.status = "solved"
    elif cancel is not None and cancel.is_set():
        out.reason, out.detail = "cancelled", "the caller cancelled it"
    else:
        out.reason, out.detail = "check_failed", "it said it was done, but the check doesn't pass"


def screen(a: Attempt) -> None:
    """Hold back finished work whose diff has security-sensitive lines. Not part of attempt(), which the A/B grades."""
    if a.status in ("solved", "unverified") and (flags := scan_diff(a.diff)):
        a.status, a.flags, a.reason = "needs_review", flags, ",".join(dict.fromkeys(f.rule for f in flags))


def handoff(a: Attempt) -> str:
    """What the next model needs to take over: why it stopped, what changed, and how the check fails."""
    name = a.run.model
    where = ("Its changes have been undone; the files are as they were before." if a.restored else
             "Its changes are still in the working tree. Keep what's right, and revert what isn't.")
    parts = [f"{name} tried this first and was stopped: {a.detail}. {where}"]
    if a.run.text and a.reason != "worker_error":
        parts.append(f"Its last message:\n{a.run.text[-1500:]}")
    if a.diff:
        more = "\n… (cut)" if a.restored else "\n… (cut; see `git diff`)"
        clipped = a.diff if len(a.diff) <= DIFF_CHARS else a.diff[:DIFF_CHARS] + more
        parts.append(f"Its diff:\n```diff\n{clipped}\n```")
    else:
        parts.append("It changed no files.")
    if a.check_output:
        parts.append(f"The end of the failing check's output:\n```\n{a.check_output[-2500:]}\n```")
    return "\n\n".join(parts)


def _label(model: str) -> str:
    m = re.match(r"claude-([a-z]+)", model)
    return m.group(1).capitalize() if m else model


def estimate(run: WorkerRun, baseline: str) -> float:
    """What the baseline model might have cost for the same work."""
    return run.priced_at(baseline) * CALIBRATION


def receipt(a: Attempt, baseline: str, handover_usd: float | None = None) -> str:
    """What is known when the worker returns. The review comes after it, so this is never the final net."""
    est, cost, turns = estimate(a.run, baseline), a.run.cost_usd, a.run.turns
    who, t = _label(a.run.model), f"{turns} turn{'s' if turns != 1 else ''}"
    spent = f"{_usd(cost)} worker"
    if handover_usd is not None:
        spent += f" + {_usd(handover_usd)} handover = {_usd(cost + handover_usd)}"
    if a.status == "escalate":
        return f"Reckon Stretcher: handed back by {who} after {t} ({spent}, {a.reason}); nothing saved"
    if a.status == "needs_review":
        return (f"Reckon Stretcher: finished on {who} in {t} ({spent}), needs a security review ({a.reason}); "
                "no saving counted")
    if a.status != "solved":
        return f"Reckon Stretcher: finished, unchecked, on {who} in {t} ({spent}); no saving counted"
    if est <= 0:
        return f"Reckon Stretcher: solved on {who} in {t} ({spent}; no {_label(baseline)} price to compare)"
    versus = f"Reckon Stretcher: solved on {who} in {t} ({spent}, vs est. {_usd(est)} on {_label(baseline)} alone)"
    if handover_usd is None:
        return f"{versus}; the main session's own cost isn't known yet, so no saving is claimed"
    return f"{versus}; {delegations.verdict(est - cost - handover_usd)} before review"


# ---------------------------------------------------------------- records and totals


def _record(sid: str, parent: str | None, d: TierDecision, model: str, baseline: str) -> None:
    con = connect()
    try:
        con.execute("INSERT INTO stretches (worker_session_id, parent_session_id, tier, model, baseline_model, status, "
                    "started_at) VALUES (?, ?, ?, ?, ?, 'running', ?)", (sid, parent, d.tier, model, baseline,
                                                                         time.time()))
        con.commit()
    finally:
        con.close()


def _finish(a: Attempt, baseline: str) -> dict:
    est = estimate(a.run, baseline)
    solved = a.status == "solved"
    # only checked work with nothing flagged counts as saved; anything else is money spent for nothing proven
    row = {"worker_usd": round(a.run.cost_usd, 6), "est_baseline_usd": round(est, 6),
           "tokens_avoided": a.run.new_tokens() if solved else 0}
    con = connect()
    try:
        con.execute("UPDATE stretches SET status = ?, reason = ?, turns = ?, worker_usd = ?, est_baseline_usd = ?, "
                    "tokens_avoided = ?, finished_at = ? WHERE worker_session_id = ?",
                    (a.status, a.reason, a.run.turns, *row.values(), time.time(), a.run.session_id))
        con.commit()
    finally:
        con.close()
    return row


def _abandon(sid: str, model: str) -> None:
    """The delegation broke off on an error. What the worker had spent by then still counts, as a loss."""
    run = WorkerRun(sid, model)
    _account(run, {}, None)
    con = connect()
    try:
        if run.cost_usd:
            con.execute("UPDATE stretches SET status = 'error', turns = ?, worker_usd = ?, "
                        "finished_at = ? WHERE worker_session_id = ?",
                        (run.turns, round(run.cost_usd, 6), time.time(), sid))
        else:
            con.execute("DELETE FROM stretches WHERE worker_session_id = ?", (sid,))
        con.commit()
    finally:
        con.close()


def worker_sessions() -> set[str]:
    """Session ids of every worker, so "the current session" is never mistaken for one of them."""
    if not (state_dir() / "state.sqlite3").is_file():
        return set()
    con = connect()
    try:
        return {r[0] for r in con.execute("SELECT worker_session_id FROM stretches")}
    finally:
        con.close()


BASIS = ("net_saved_usd is an estimate: what the baseline model might have cost on the solved tasks, minus "
         "net_total_usd, which is the workers plus what the main session spent handing over and reviewing "
         "(orchestrator_overhead_usd). Below 0, delegating cost more than it saved. Hand-backs, unchecked runs, runs "
         "held for a security review, and runs whose main session can't be read (overhead_unknown) are credited with "
         "nothing, and their workers still count as spent. The baseline is the workers' own tokens at that model's "
         f"list price, times {CALIBRATION:.2f}. Over two sets of benchmark tasks that Opus also ran, it came out 24% "
         "too high on one and 23% too low on the other, and 53% too high on 3 new tasks; single tasks were off by up "
         "to 2x. opus_tokens_avoided leaves out cache reads, counts only checked work, and doesn't subtract what the "
         "main session used. None of this is a measure of plan limits.")


def _settle(only: str | None) -> None:
    """Fill in overheads from the main sessions' transcripts: again for `only`, once for each other session."""
    con = connect()
    try:
        where, args = (("parent_session_id = ?", (only,)) if only else
                       ("parent_session_id IS NOT NULL AND overhead_usd IS NULL", ()))
        for (sid,) in con.execute(f"SELECT DISTINCT parent_session_id FROM stretches WHERE {where}", args).fetchall():
            if paths := transcripts_of(sid):
                delegations.settle(con, parse_transcript(paths[0]))
    finally:
        con.close()


def totals(parent: str | None = None) -> dict:
    """Delegations so far: for one parent session, or all of them."""
    out = {"delegated": 0, "solved": 0, "needs_review": 0, "unverified": 0, "handed_back": 0, "overhead_unknown": 0,
           "est_baseline_usd": 0.0, "opus_tokens_avoided": 0, "worker_usd": 0.0,
           "orchestrator_overhead_usd": 0.0, "net_total_usd": 0.0, "net_saved_usd": 0.0}
    if not (state_dir() / "state.sqlite3").is_file():
        return out
    _settle(parent)
    con = connect()
    try:
        where, args = ("WHERE parent_session_id = ?", (parent,)) if parent else ("", ())
        rows = con.execute("SELECT status, baseline_model, worker_usd, est_baseline_usd, tokens_avoided, overhead_usd "
                           f"FROM stretches {where}", args).fetchall()
    finally:
        con.close()
    for status, baseline, usd, est, tokens, overhead in rows:
        if status == "running":
            continue
        out["delegated"] += 1
        out[status if status in ("solved", "needs_review", "unverified") else "handed_back"] += 1
        out["opus_tokens_avoided"] += tokens if "opus" in baseline else 0
        out["overhead_unknown"] += overhead is None
        credit = est if status == "solved" and overhead is not None else 0.0
        out["est_baseline_usd"] = round(out["est_baseline_usd"] + credit, 6)
        for k, v in delegations.net(status, usd, credit, overhead or 0.0).items():
            out[k] = round(out[k] + v, 6)
    return out


def _spent() -> float:
    """By every worker so far, for RECKON_STRETCH_MAX_USD."""
    if not (state_dir() / "state.sqlite3").is_file():
        return 0.0
    con = connect()
    try:
        return con.execute("SELECT COALESCE(SUM(worker_usd), 0) FROM stretches WHERE status != 'running'").fetchone()[0]
    finally:
        con.close()


# ---------------------------------------------------------------- the tool


def stretch(task: str, cwd: str | Path, verify: str | None = None, files: list[str] | None = None,
            may_edit_tests: bool = False, parent: str | None = None, baseline: str | None = None,
            limits: Limits | None = None, cancel: threading.Event | None = None,
            progress: Callable[[int, str], None] | None = None, restore_on_handback: bool = False,
            handover: Callable[[], float | None] = lambda: None) -> dict:
    """Delegate one task. Raises StretchError if it can't be started as asked. `handover` says what the main session
    has spent on this delegation; it's asked once the worker is done, when the calling reply is on disk."""
    if os.environ.get(WORKER_ENV):
        raise StretchError("this is already a Stretcher worker; it can't delegate again")
    if fcntl is None:
        raise StretchError("the Stretcher needs macOS or Linux")
    cwd = Path(cwd).expanduser()
    if not cwd.is_dir():
        raise StretchError(f"{cwd} isn't a folder")
    argv = parse_check(verify) if verify else None
    top = toplevel(cwd)
    d = classify_task_tier(task, files, has_tests=argv is not None)
    if d.tier == "opus":
        return {"status": "keep", "tier": "opus", "reason": d.reason, "signals": d.signals,
                "next": "Not delegated. Do this one yourself."}
    model = (os.environ.get("RECKON_STRETCH_MODEL") if d.tier == "haiku" else None) or d.model
    baseline = baseline or os.environ.get("RECKON_STRETCH_BASELINE") or BASELINE
    prompt = task.strip()
    if files:
        prompt += "\n\nFiles expected to change: " + ", ".join(files)
    allowed = list(ALLOWED)
    if verify:
        prompt += f"\n\nThe work is done when this passes: `{verify}`"
        allowed.append(f"Bash({verify.strip()}:*)")
    sid = str(uuid.uuid4())
    lock_dir = state_dir()
    lock_dir.mkdir(parents=True, exist_ok=True)
    name = hashlib.sha256(str(top).encode()).hexdigest()[:16]
    with open(lock_dir / f"stretch-{name}.lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise StretchError("a worker is already running in this checkout; wait for it to finish") from None
        cap = float(os.environ.get("RECKON_STRETCH_MAX_USD") or 0)
        if cap and _spent() >= cap:
            raise StretchError(f"workers have already spent RECKON_STRETCH_MAX_USD (${cap:g}) in total")
        _record(sid, parent, d, model, baseline)
        try:
            check = (lambda: command_check(argv, cwd, cancel=cancel)) if argv else None
            a = attempt(prompt, cwd, model, limits or Limits(), check, allowed=allowed, denied=DENIED,
                        may_edit_tests=may_edit_tests, session_id=sid, cancel=cancel,
                        progress=progress, restore_on_handback=restore_on_handback)
        except BaseException:
            _abandon(sid, model)
            raise
        screen(a)
        row = _finish(a, baseline)
    paid = handover()
    known = paid is not None and (a.status != "solved" or row["est_baseline_usd"] > 0)
    so_far = delegations.net(a.status, row["worker_usd"], row["est_baseline_usd"], paid or 0.0) if known else \
        dict.fromkeys(("orchestrator_overhead_usd", "net_total_usd", "net_saved_usd"))
    row = {**so_far, **row, "net_covers": "worker and handover, before review" if known else "unknown"}
    out = {"status": {"escalate": "escalated"}.get(a.status, a.status), "tier": d.tier, "model": model,
           "routing_reason": d.reason, "receipt": receipt(a, baseline, paid), "turns": a.run.turns,
           "wall_s": a.run.wall_s, **row, "baseline_model": baseline, "worker_session_id": sid,
           "restore_tree": a.before}
    if a.status == "escalate":
        out |= {"reason": a.reason, "restored": a.restored, "handoff": handoff(a),
                "next": "Take this over yourself, starting from the hand-off. Don't delegate it again."}
    else:
        out |= {"summary": a.run.text[-1500:], "diff": a.diff[:DIFF_CHARS], "next": NEXT[a.status]}
    if a.status == "needs_review":
        out |= {"flags": [vars(f) for f in a.flags[:MAX_FLAGS]], "flags_total": len(a.flags),
                "check": "passed" if argv else "none was given: test it too"}
    return out

