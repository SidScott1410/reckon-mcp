"""Claude Code transcript -> classified tool calls -> dollars.

Claude Code writes one JSONL per session under ~/.claude/projects/<project>/.
The fields used here, as observed in Claude Code 2.1.x transcripts:

  assistant record   message.id, message.model, message.usage, message.content[]
                     (content blocks of type "tool_use" carry id, name, input).
                     One API response is written as several records, one per
                     content block, sharing message.id and repeating the same
                     usage. Records are merged by id so tokens count once.
  user record        message.content[] blocks of type "tool_result" carry
                     tool_use_id, content and is_error; the record's
                     toolUseResult holds structured output (Bash stdout/stderr,
                     Read file slice, Edit originalFile).
  usage              input_tokens, output_tokens, cache_read_input_tokens,
                     cache_creation_input_tokens, cache_creation.{ephemeral_5m,
                     ephemeral_1h}_input_tokens.

The format is undocumented and changes. Unknown lines are skipped and counted.

Cost attribution: a turn (one API response) that emits k tool calls assigns
cost/k to each call: the tokens spent deciding to make it. A turn with no
tool call is a "respond" turn; its cost is in the total and counted as useful.

Classification is conservative, as in agent-cost: a call is useful unless the
trace shows it was loop waste. Three loop patterns are detected:

  bash_retry      3+ consecutive failing Bash calls with similar signatures
                  (other tools may sit between them; a passing Bash ends it)
  repeated_read   the same file slice Read 3+ times with no write to the file
                  in between; every read after the first is waste
  edit_rollback   an edit undone within a few calls, by a reverse Edit, a Write
                  restoring the original, or git checkout/restore of the file

Each loop records the call at which a circuit breaker would have fired (the
third failure, the third read, the reverting call) and the loop waste spent
after that point: what stopping there would have saved.

"Verified" useful spend is the subset with positive evidence: a passing test
run, an edit or write that was not rolled back, an error that was resolved.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Iterable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from .pricing import lookup, usage_cost_usd

LOOP_THRESHOLD = 3
LOOP_MAX_GAP = 8  # most calls allowed between two repeats of one failure; further apart is not one loop
ROLLBACK_WINDOW = 6  # calls within which an undo counts as an immediate rollback
EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
_TEST_CMD = re.compile(
    r"\b(pytest|py\.test|unittest|tox|nox|jest|vitest|mocha|go test|cargo test|npm (run )?test|"
    r"yarn test|pnpm test|make test|rspec|phpunit|ctest|mvn test|gradle test|evals?/\S+\.py|"
    r"runtests\.py|bin/test)\b"
)
# A test run's own failure summary. Checked only for test commands, because a pipe such as
# `pytest 2>&1 | tail -30` returns tail's exit code (0), so Claude Code records the failing
# run as a success. Matching only test commands keeps a stray "FAILED" in other output from
# counting.
_TEST_FAILURE = re.compile(
    r"^FAILED \((?:failures|errors)=\d+"          # unittest
    r"|\b[1-9]\d* (?:failed|errors?)\b(?=[^\n]*\bin \d)"  # pytest: "1 failed, 3 passed in 0.12s"
    r"|^=+ .*\b[1-9]\d* (?:failed|errors?)\b"     # pytest summary bar
    r"|^Tests:\s+[1-9]\d* failed"                  # jest / vitest
    r"|^\s*[1-9]\d* failing\b"                    # mocha
    r"|^(?:--- )?FAIL\b"                           # go test
    r"|^test result: FAILED"                       # cargo test
    # markers near the *start* of the output, for runs cut short by `| head`:
    r"|^=+ (?:FAILURES|ERRORS) =+\s*$"              # pytest section header
    r"|^FAILED \S+::\S+"                            # pytest short summary line
    r"|^(?:FAIL|ERROR): \w+ \(",                     # unittest failure header
    re.MULTILINE,
)
_GIT_RESTORE = re.compile(r"\bgit\s+(checkout|restore)\b(?:\s+\S+)*?\s+(?:--\s+)?(\S+)\s*$")

Category = Literal["useful", "waste"]
LoopKind = Literal["bash_retry", "repeated_read", "edit_rollback", "patching_plateau"]


def default_transcript_dir() -> Path:
    return Path(os.environ.get("CLAUDE_TRANSCRIPT_DIR") or Path.home() / ".claude" / "projects")


# ---------------------------------------------------------------- models


class ToolCall(BaseModel):
    index: int
    id: str
    name: str
    input: dict = Field(default_factory=dict)
    timestamp: datetime | None = None
    turn_id: str | None = None
    model: str | None = None
    is_error: bool = False
    has_result: bool = False
    output: str = ""
    result_meta: dict = Field(default_factory=dict)
    content_hash: str | None = None  # Read only: fingerprint of what the read returned
    error_sig: str = ""  # failures only: the line that identifies the failure (see error_signature)
    refused: bool = False  # the harness refused it before it ran (permission, approval): not an attempt
    test_counts: list[int] | None = None  # Bash test runs: [passed, total], when the summary could be read
    diagnostics: int | None = None  # Bash linter or type-checker runs: how many findings
    test_seconds: float | None = None  # how long the runner says the tests took
    delegation: dict | None = None  # stretch_delegate only: the worker's id, status, costs and the files it changed
    tail: str = ""  # failures and test runs: the end of the output (`output` keeps the start)
    cost_usd: float = 0.0
    category: Category = "useful"
    label: str = "ok"
    loop_id: int | None = None

    def brief(self) -> str:
        i = self.input
        if self.name == "Bash":
            return _clip(str(i.get("command", "")), 100)
        if "file_path" in i:
            return str(i["file_path"])
        return _clip(json.dumps(i, sort_keys=True), 100)


class Loop(BaseModel):
    id: int
    kind: LoopKind
    signature: str
    call_indices: list[int]
    trip_index: int  # the tool call at which the circuit breaker fires
    waste_usd: float
    avoidable_usd: float  # loop waste spent after trip_index
    advice: str


class Turn(BaseModel):
    id: str
    model: str | None
    timestamp: datetime | None
    usage: dict
    cost_usd: float | None
    tool_ids: list[str] = Field(default_factory=list)


class RepeatAllowance(BaseModel):
    """Repeats the user explicitly asked for in a prompt ("run `x` three times", "check if it's flaky")."""
    count: int
    commands: list[str] = Field(default_factory=list)  # backticked commands in the prompt; empty = any Bash
    phrase: str = ""


class Prompt(BaseModel):
    before_call: int  # index of the first tool call issued after this prompt
    before_turn: int = 0  # and of the first model reply
    text: str
    allowance: RepeatAllowance | None = None


class Trajectory(BaseModel):
    path: str | None = None
    session_id: str | None = None
    turns: list[Turn] = Field(default_factory=list)
    calls: list[ToolCall] = Field(default_factory=list)
    prompts: list[Prompt] = Field(default_factory=list)
    skipped_lines: int = 0
    claude_code_reported_cost_usd: float | None = None  # from a `cost-state` record, when Claude Code wrote one
    cwd: str | None = None  # the session's working directory, from the first record that has one


class LedgerReport(BaseModel):
    session_id: str | None
    path: str | None
    window_minutes: int | None
    started_at: datetime | None
    ended_at: datetime | None
    models: list[str]
    unpriced_models: list[str]
    price_origin: list[str]
    turns: int
    tool_calls: int
    total_spend_usd: float
    useful_spend_usd: float
    verified_useful_spend_usd: float
    wasted_spend_usd: float
    respond_spend_usd: float
    efficiency_ratio: float
    burn_rate_usd_per_hour: float
    avoidable_spend_usd: float  # loop waste after the first trip: what stopping there would have saved
    first_trip_index: int | None
    loops: list[Loop]
    calls: list[ToolCall]
    skipped_lines: int = 0
    claude_code_reported_cost_usd: float | None = None
    cwd: str | None = None  # the session's working directory
    testless_progress: dict | None = None  # see progress.py; None if the session ran tests

    def receipt(self) -> str:
        return format_receipt(self.total_spend_usd, self.useful_spend_usd, self.wasted_spend_usd)


def format_receipt(total: float, useful: float, waste: float) -> str:
    """Cents, except for sessions under $0.10 (Haiku, short runs), where cents would round real waste
    to "$0.00" next to an efficiency below 100%. Those get a third decimal."""
    eff = (useful / total * 100) if total > 0 else 100.0
    d = 3 if 0 < total < 0.10 else 2
    return (f"Reckon Summary: ${total:.{d}f} total | ${useful:.{d}f} useful work "
            f"({eff:.0f}% efficiency) | ${waste:.{d}f} loop waste")


# ---------------------------------------------------------------- parsing


def _clip(s: str, n: int) -> str:
    return s if len(s) <= n else s[: n - 1] + "…"


def _ts(s) -> datetime | None:
    if not isinstance(s, str) or not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


def _blocks(msg: dict) -> list[dict]:
    c = msg.get("content") if isinstance(msg, dict) else None
    return [b for b in c if isinstance(b, dict)] if isinstance(c, list) else []


def _result_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(b.get("text", "")) for b in content if isinstance(b, dict))
    return ""


def _read_fingerprint(tur, text: str) -> str | None:
    """Hash of what a Read returned: image bytes or file text from toolUseResult, else the result text."""
    f = tur.get("file") if isinstance(tur, dict) and isinstance(tur.get("file"), dict) else {}
    body = f.get("base64") or f.get("content")
    if not isinstance(body, str) or not body:
        body = text
    return hashlib.sha1(body.encode("utf-8", "replace")).hexdigest() if body else None


def _delegation(text: str) -> dict | None:
    """What stretch_delegate returned, from the full text: `output` keeps only its start. None if no worker ran."""
    try:
        r = json.loads(text)
        sid, status = r["worker_session_id"], r["status"]
        return {"worker_session_id": str(sid), "status": str(status), "worker_usd": float(r["worker_usd"]),
                "est_baseline_usd": float(r["est_baseline_usd"]),
                "files": re.findall(r"(?m)^diff --git a/.+ b/(.+)$", str(r.get("diff") or ""))}
    except (ValueError, KeyError, TypeError):
        return None


def _without_payload(tur: dict) -> dict:
    """Drop inline file bodies (base64 images can be hundreds of KB) once they have been fingerprinted."""
    f = tur.get("file")
    if isinstance(f, dict) and ("base64" in f or "content" in f):
        return {**tur, "file": {k: v for k, v in f.items() if k not in ("base64", "content")}}
    return tur


def parse_records(records: Iterable[dict], path: str | None = None) -> Trajectory:
    from .progress import diagnostics

    traj = Trajectory(path=path)
    turns: dict[str, Turn] = {}
    calls: dict[str, ToolCall] = {}
    order: list[str] = []
    for rec in records:
        if not isinstance(rec, dict):
            traj.skipped_lines += 1
            continue
        traj.session_id = traj.session_id or rec.get("sessionId") or rec.get("session_id")
        traj.cwd = traj.cwd or rec.get("cwd")
        typ = rec.get("type")
        msg = rec.get("message") if isinstance(rec.get("message"), dict) else {}
        ts = _ts(rec.get("timestamp"))
        if typ == "assistant":
            mid = msg.get("id") or rec.get("uuid") or f"anon-{len(turns)}"
            usage = msg.get("usage") if isinstance(msg.get("usage"), dict) else {}
            turn = turns.get(mid)
            if turn is None:
                turn = Turn(id=mid, model=msg.get("model"), timestamp=ts, usage=usage, cost_usd=None)
                turns[mid] = turn
            elif usage:
                turn.usage = usage  # repeated per content block; keep the latest copy
            for b in _blocks(msg):
                if b.get("type") == "tool_use" and b.get("id") and b["id"] not in calls:
                    calls[b["id"]] = ToolCall(
                        index=len(order), id=b["id"], name=str(b.get("name", "?")),
                        input=b.get("input") if isinstance(b.get("input"), dict) else {},
                        timestamp=ts, turn_id=mid, model=msg.get("model"),
                    )
                    order.append(b["id"])
                    turn.tool_ids.append(b["id"])
        elif typ == "user" and (text := user_prompt_text(rec)) is not None:
            traj.prompts.append(Prompt(before_call=len(order), before_turn=len(turns), text=_clip(text, 6000),
                                       allowance=requested_repeats(text)))
        elif typ == "user":
            tur = rec.get("toolUseResult")
            for b in _blocks(msg):
                if b.get("type") != "tool_result":
                    continue
                c = calls.get(b.get("tool_use_id"))
                if c is None:
                    continue
                c.has_result = True
                text = _result_text(b.get("content"))
                c.is_error = bool(b.get("is_error"))
                if not c.is_error and c.name == "Bash":
                    c.is_error = masked_test_failure(str(c.input.get("command", "")), text)
                c.output = _clip(text, 2000)
                if c.name.endswith("stretch_delegate"):
                    c.delegation = _delegation(text)
                if c.name == "Bash":
                    counts = parse_test_counts(text) if _is_test(str(c.input.get("command", ""))) else None
                    c.test_counts = list(counts) if counts else None
                    c.test_seconds = parse_test_seconds(text) if counts else None
                    c.diagnostics = diagnostics(str(c.input.get("command", "")), text)
                if (c.is_error or c.test_counts) and len(text) > 2000:
                    c.tail = text[-2500:]
                if c.is_error:
                    c.error_sig = failure_signature(c.name, c.input, text)  # full text: summaries come last
                    c.refused = refused_before_running(text)
                if c.name == "Read" and not c.is_error:
                    c.content_hash = _read_fingerprint(tur, text)
                if isinstance(tur, dict):
                    c.result_meta = _without_payload(tur)
        elif typ == "cost-state" and isinstance(rec.get("totalCostUSD"), int | float):
            traj.claude_code_reported_cost_usd = float(rec["totalCostUSD"])
        elif typ is None:
            traj.skipped_lines += 1
    for t in turns.values():
        t.cost_usd = usage_cost_usd(t.model, t.usage) if t.model else 0.0
        if t.tool_ids:
            share = (t.cost_usd or 0.0) / len(t.tool_ids)
            for tid in t.tool_ids:
                calls[tid].cost_usd = share
    traj.turns = list(turns.values())
    traj.calls = [calls[i] for i in order]
    return traj


def parse_transcript(path: str | Path) -> Trajectory:
    path = Path(path)
    recs: list[dict] = []
    skipped = 0
    with path.open(encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                recs.append(json.loads(line))
            except json.JSONDecodeError:
                skipped += 1
    traj = parse_records(recs, path=str(path))
    traj.skipped_lines += skipped
    return traj


def latest_transcript(root: Path | None = None, exclude: Iterable[str] = ()) -> Path | None:
    """The most recently written session, skipping the session ids in `exclude` (the Stretcher's workers)."""
    root = root or default_transcript_dir()
    if not root.exists():
        return None
    skip = set(exclude)
    files = [p for p in root.rglob("*.jsonl") if p.is_file() and "subagents" not in p.parts
             and p.stem not in skip]
    return max(files, key=lambda p: p.stat().st_mtime) if files else None


# ---------------------------------------------------------------- signatures


def bash_signature(cmd: str) -> str:
    """Strip `cd x &&` prefixes and env assignments, keep the first three words, numbers -> N."""
    parts = [p.strip() for p in re.split(r"&&|;|\|\|", cmd) if p.strip()]
    parts = [p for p in parts if not re.match(r"^(cd|export|source|\.)\s", p)] or parts or [""]
    head = re.split(r"(?<!\|)\|(?!\|)", parts[0])[0]  # the command, not what it pipes into
    words = [w for w in head.split() if not re.match(r"^\w+=|^\d*>&?\d*$|^&>", w)]  # no env, no 2>&1
    return re.sub(r"\b\d+\b", "N", " ".join(words[:3]))


# Lines that identify a failure, most specific first. For test runs it is the set of failing tests,
# so a run that fails a *different* test is progress, not a repeat.
_FAILING_TESTS = (
    re.compile(r"^(?:FAILED|ERROR) (\S+)"),          # pytest short summary (complete list)
    re.compile(r"^(?:FAIL|ERROR): (\S+ \([^)]*\))"),  # unittest
    re.compile(r"^--- FAIL: (\S+)"),                 # go test
    re.compile(r"^\s*●\s+(.+)$"),                      # jest
)
_ERROR_LINE = re.compile(
    r"^E\s{2,}\S"                                    # pytest assertion detail
    r"|\b[A-Z]\w*(?:Error|Exception)\b"              # exception names
    r"|\berror(?:\[\w+\])?:|\bfatal:|No such file or directory|command not found|Permission denied"
    r"|tool_use_error")
_HARNESS_NOISE = ("Shell cwd was reset", "[This command modified")
_INLINE_SCRIPT = re.compile(r"^(?:python3?|node|ruby|perl|bash|sh|zsh)\s+(?:-\s|-c\s|-e\s|-\s*<<|<<)")


# pytest prints one of these per failing test *before* the summary, so a run cut short by `| head`
# still shows some of them: a partial list.
_PYTEST_SECTION = re.compile(r"^_{3,} (\S+) _{3,}$")


def _test_name(test_id: str) -> str:
    """`tests/t.py::Class::test_x` -> `Class.test_x`, the form pytest's section headers use."""
    return test_id.split("::", 1)[1].replace("::", ".") if "::" in test_id else test_id


def error_signature(output: str) -> str:
    """What identifies a failure: the failing tests, else the first error line, else the first line.
    `tests: a b` is the complete set of failing tests; `tests~: a` is a partial one, from output that
    was cut off before pytest's summary."""
    lines = [ln.strip() for ln in (output or "").splitlines()]
    lines = [ln for ln in lines if ln and not ln.lower().startswith("exit code") and not ln.startswith(_HARNESS_NOISE)]
    for i, rx in enumerate(_FAILING_TESTS):
        tests = sorted({_test_name(m.group(1)) if i == 0 else m.group(1) for ln in lines if (m := rx.match(ln))})
        if tests:
            return "tests: " + " ".join(tests)[:200]
    partial = sorted({m.group(1) for ln in lines if (m := _PYTEST_SECTION.match(ln))})
    if partial:
        return "tests~: " + " ".join(partial)[:200]
    hit = next((ln for ln in lines if _ERROR_LINE.search(ln)), lines[0] if lines else "")
    return re.sub(r"\b\d+(?:\.\d+)?\b", "N", hit)[:160]


_REFUSED = re.compile(
    r"needs approval|requires approval|can't be checked before it runs|haven't granted it yet"
    r"|Permission to use \S+ (?:has been|was) denied|The user doesn't want to proceed|user (?:denied|rejected)"
    r"|tool use was rejected", re.I)


def refused_before_running(text: str) -> bool:
    """Claude Code refused the call before it ran (no permission, needs approval). That's not an
    attempt: it neither extends nor breaks a failure streak. The hook never sees these at all."""
    return bool(_REFUSED.search((text or "")[:600]))


def command_key(cmd: str) -> str:
    """Bash command identity. Inline scripts (`python3 - <<EOF`, `node -e`) all share their first
    words, so for them the whole normalised command is the key."""
    parts = [p.strip() for p in re.split(r"&&|;|\|\|", cmd) if p.strip()]
    body = next((p for p in parts if not re.match(r"^(cd|export|source|\.)\s", p)), cmd.strip())
    if _INLINE_SCRIPT.match(body):
        return re.sub(r"\s+", " ", cmd.strip())
    return bash_signature(cmd)


def failure_target(tool: str, inp: dict) -> str:
    if tool == "Bash":
        return command_key(str(inp.get("command", "")))
    for k in ("file_path", "notebook_path", "path", "url", "pattern"):
        if inp.get(k):
            return f"{k}={inp[k]}"
    return json.dumps(inp, sort_keys=True)[:200]


def same_failure(a: tuple[str, str, str], b: tuple[str, str, str]) -> bool:
    """(tool, target, error_sig) pairs. A loop is the same failure repeating: same tool, and the same
    error (whatever the command), or, with no error text to compare, the same target. A different
    error from the same command is progress, not a repeat."""
    (ta, ga, ea), (tb, gb, eb) = a, b
    if ta != tb:
        return False
    if ea.startswith("tests~: ") or eb.startswith("tests~: "):
        # a run cut off by `| head` lists only its first failures: same failure if they're among the others
        sa, sb = (set(e.split(": ", 1)[1].split()) if e.startswith("tests") else None for e in (ea, eb))
        if sa is not None and sb is not None:
            return sa <= sb or sb <= sa
    if ea and eb:
        return ea == eb
    return ga == gb


def resolves(failure: tuple[str, str, str] | None, tool: str, inp: dict) -> bool:
    """Does this *successful* call end a failure streak? Only if it is the failing thing now working:
    the same command (or any test run) passing for Bash, or the same tool succeeding for other tools.
    A diagnostic `cat` or `grep` between failing test runs is not a fix, so it does not end the loop."""
    if failure is None or tool != failure[0]:
        return False
    if tool == "Bash":
        cmd = str(inp.get("command", ""))
        if _is_test(cmd):  # a test command passing resolves only if it actually ran the tests
            return _runs_tests(cmd)
        return failure_target(tool, inp) == failure[1]
    return True


def _failure(c: ToolCall) -> tuple[str, str, str]:
    return (c.name, failure_target(c.name, c.input), c.error_sig)


def _similar(a: ToolCall, b: ToolCall) -> bool:
    return same_failure(_failure(a), _failure(b))


def parse_test_counts(text: str) -> tuple[int, int] | None:
    from .plateau import parse_test_counts as parse

    return parse(text)


_TEST_SECONDS = re.compile(r"(?:^Ran \d+ tests? in|\b\d+ [a-z]+,? in) ([\d.]+) ?s(?:econds)?\b", re.M)


def parse_test_seconds(text: str) -> float | None:
    """The duration a test runner printed in its own summary (pytest, unittest, sympy); the last one wins."""
    found = _TEST_SECONDS.findall(text or "")
    try:
        return float(found[-1]) if found else None
    except ValueError:
        return None


_LOOKS_UP = re.compile(r"\s*[({]?\s*(?:which|type|command -v|whereis|echo|ls|cat|grep|rg|cd)\b")


def _is_test(cmd: str) -> bool:
    return bool(_TEST_CMD.search(cmd))


# Test commands that run no tests, or not the project's: passing says nothing about the failure.
_NOT_A_TEST_RUN = re.compile(r"(?:^|\s)(?:--co|--collect-only|--trace-config|--fixtures|--markers|--version|--help)\b"
                             r"|--rootdir[= ]")
# Test commands that select some tests: their failing set is a subset of the suite's, not a new one.
# a node id (`tests/test_a.py::test_x`, `tests::Case`), not `-W error::DeprecationWarning`
_SELECTS_TESTS = re.compile(r"\S\.py::\w|\s-k[\s=]|--deselect\b|--lf\b|--last-failed\b")


def _runs_tests(cmd: str) -> bool:
    return _is_test(cmd) and not _NOT_A_TEST_RUN.search(cmd)


def failure_signature(tool: str, inp: dict, text: str) -> str:
    """error_signature, plus: a test run that selected particular tests (`pytest t.py::test_add`,
    `-k`, `--lf`) reports a partial failing set, so it matches the full run it narrows down."""
    sig = error_signature(text)
    if tool == "Bash" and sig.startswith("tests: ") and _SELECTS_TESTS.search(str(inp.get("command", ""))):
        sig = "tests~: " + sig.split(": ", 1)[1]
    return sig


_TEST_DID_NOT_RUN = re.compile(r"command not found|No module named (?:pytest|unittest)|No such file or directory"
                               r"|ERROR: file or directory not found|no tests ran")


def masked_test_failure(command: str, output: str) -> bool:
    """A test command whose output reports failures, or shows the tests never ran (`python` not found,
    pytest not installed), whatever its exit code said: `cmd | tail` exits 0 either way."""
    if not command or not _is_test(command):
        return False
    out = output or ""
    return bool(_TEST_FAILURE.search(out) or _TEST_DID_NOT_RUN.search(out))


# ---------------------------------------------------------------- requested repeats
#
# Identical failing runs are what a thrashing loop looks like, and an agent can always claim it is
# "checking for flakiness". So the only thing that excuses a repeat is the *user's* prompt asking for
# it, and only up to the number asked for. Repeats beyond that go through loop detection as usual.

_NUMBER_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
                 "nine": 9, "ten": 10, "twice": 2, "thrice": 3}
_REPEAT_COUNT = re.compile(
    r"\b(?P<n>\d{1,3}|one|two|three|four|five|six|seven|eight|nine|ten)\s*(?:x|times|runs)\b"
    r"|\b(?P<w>twice|thrice)\b", re.IGNORECASE)
_FLAKY = re.compile(r"\bflak(?:y|iness|es|e)\b", re.IGNORECASE)
FLAKY_DEFAULT_RUNS = LOOP_THRESHOLD  # "is it flaky?" with no number: allow a loop's worth of runs
MAX_ALLOWANCE = 100
_NOT_A_PROMPT = ("<task-notification", "<system-reminder", "<command-", "<local-command", "Caveat:",
                 "This session is being continued", "[Request interrupted")
_BACKTICKED = re.compile(r"`([^`\n]{2,200})`")


def user_prompt_text(rec: dict) -> str | None:
    """The text of a record the user typed, or None for tool results, meta and injected records."""
    if rec.get("type") != "user" or rec.get("isMeta") or rec.get("isCompactSummary"):
        return None
    msg = rec.get("message") if isinstance(rec.get("message"), dict) else {}
    content = msg.get("content")
    if isinstance(content, str):
        text = content
    elif isinstance(content, list) and content and all(
            isinstance(b, dict) and b.get("type") == "text" for b in content):
        text = "\n".join(str(b.get("text", "")) for b in content)
    else:
        return None
    return None if text.lstrip().startswith(_NOT_A_PROMPT) else text


def requested_repeats(prompt: str) -> RepeatAllowance | None:
    m = _REPEAT_COUNT.search(prompt or "")
    if m:
        word = (m.group("n") or m.group("w")).lower()
        count = int(word) if word.isdigit() else _NUMBER_WORDS[word]
    elif (f := _FLAKY.search(prompt or "")):
        m, count = f, FLAKY_DEFAULT_RUNS
    else:
        return None
    if count < 2:
        return None
    cmds = [c.strip() for c in _BACKTICKED.findall(prompt) if " " in c.strip() or _is_test(c)]
    return RepeatAllowance(count=min(count, MAX_ALLOWANCE), commands=cmds, phrase=m.group(0))


def allowance_covers(allowance: RepeatAllowance | None, command: str) -> bool:
    if allowance is None:
        return False
    if not allowance.commands:
        return True
    sig = bash_signature(command)
    return any(c in command or bash_signature(c) == sig for c in allowance.commands)


# ---------------------------------------------------------------- classification


_ADVICE: dict[str, str] = {
    "bash_retry": ("Stop re-running `{sig}`: it failed {n} times in a row the same way. Read the whole error "
                   "once, write down one hypothesis, test it with a single targeted command (one test, stop at "
                   "the first failure), and change the approach rather than the same line. If two hypotheses "
                   "fail, ask the user."),
    "repeated_read": ("`{sig}` was read {n} times without being changed. Note what you need from it once, or "
                      "grep for the symbol instead of re-reading the file."),
    "patching_plateau": ("Stop patching `{sig}`: {cycles} edit-and-test cycles in a row left the passing-test "
                         "count at {passed}/{total} or lower. Read the failing test's assertion and check the "
                         "environment (which interpreter and test runner run, stale `__pycache__`) before the "
                         "next edit. `get_fresh_eyes_brief` collects both."),
    "edit_rollback": ("An edit to `{sig}` was undone {n_after} call(s) later. Decide between the two versions "
                      "before editing again, and say why the first change was wrong."),
}


def classify(traj: Trajectory) -> list[Loop]:
    """Label every call in place and return the loops found."""
    calls = traj.calls
    loops: list[Loop] = []

    def add_loop(kind: LoopKind, sig: str, idx: list[int], trip: int, **fmt) -> None:
        lid = len(loops)
        for i in idx:
            calls[i].category, calls[i].label, calls[i].loop_id = "waste", kind, lid
        waste = sum(calls[i].cost_usd for i in idx)
        avoid = sum(calls[i].cost_usd for i in idx if i > trip)
        loops.append(Loop(id=lid, kind=kind, signature=sig, call_indices=idx, trip_index=trip,
                          waste_usd=waste, avoidable_usd=avoid,
                          advice=_ADVICE[kind].format(sig=sig, n=len(idx), **fmt)))

    # positive evidence first; loop detection overrides it below
    for c in calls:
        if c.is_error:
            c.label = "unresolved_error"
        elif c.name == "Bash" and _is_test(str(c.input.get("command", ""))):
            c.label = "test_pass"
        elif c.name in EDIT_TOOLS and c.has_result:
            c.label = "clean_write" if c.name == "Write" else "clean_edit"
    # an error is resolved when a later call resolves it: the same command (or any test run) passing,
    # or, for other tools, the same tool succeeding. An unrelated `ls` succeeding resolves nothing.
    successes = [d for d in calls if not d.is_error and d.has_result]
    for c in calls:
        if c.is_error and any(d.index > c.index and resolves(_failure(c), d.name, d.input) for d in successes):
            c.label = "resolved_error"

    # 0. repeats the user asked for: neither waste nor part of a retry streak
    excused: set[int] = set()
    prompts = sorted(traj.prompts, key=lambda p: p.before_call)
    for k, p in enumerate(prompts):
        if p.allowance is None:
            continue
        end = prompts[k + 1].before_call if k + 1 < len(prompts) else len(calls)
        budget = p.allowance.count
        for c in calls[p.before_call:end]:
            if budget <= 0:
                break
            if c.name == "Bash" and c.has_result and allowance_covers(p.allowance, str(c.input.get("command", ""))):
                budget -= 1
                if c.is_error:
                    excused.add(c.index)
                    c.label = "requested_repeat"

    # 1. bash retry loops
    streak: list[ToolCall] = []

    def close() -> None:
        if len(streak) >= LOOP_THRESHOLD:
            cmds = [str(c.input.get("command", "")) for c in streak]
            # name the loop by what keeps failing: the test run, if one is in the streak
            # an inline script (`python3 - <<EOF`, `python -c '…'`) is one command: its `;` are code, not commands
            lead = next((part for cmd in cmds if not _INLINE_SCRIPT.match(cmd.strip()) and "<<" not in cmd
                         for part in re.split(r"&&|;|\|\|", cmd)
                         if _is_test(part) and not _LOOKS_UP.match(part)), cmds[0])
            add_loop("bash_retry", bash_signature(lead.strip().lstrip("({ ")),
                     [c.index for c in streak], streak[LOOP_THRESHOLD - 1].index)
        streak.clear()

    for c in calls:
        if c.name != "Bash" or not c.has_result or c.index in excused or c.refused:
            continue
        if not c.is_error:
            if streak and resolves(_failure(streak[-1]), c.name, c.input):
                close()
        elif streak and (not _similar(streak[-1], c) or c.index - streak[-1].index - 1 > LOOP_MAX_GAP):
            close()
            streak.append(c)
        else:
            streak.append(c)
    close()

    # 2. repeated reads of an unchanged slice
    runs: dict[tuple, list[int]] = {}

    def flush(key: tuple) -> None:
        idx = runs.pop(key, [])
        if len(idx) >= LOOP_THRESHOLD:
            add_loop("repeated_read", _slice_label(key), idx[1:], idx[LOOP_THRESHOLD - 1])

    for c in calls:
        path = c.input.get("file_path") or c.input.get("notebook_path")
        if c.name in EDIT_TOOLS and path:
            for key in [k for k in runs if k[0] == path]:
                flush(key)
        elif c.name == "Bash":
            # a command that names the file may have regenerated it (a screenshot, a build output)
            cmd = str(c.input.get("command", ""))
            for key in [k for k in runs if os.path.basename(k[0]) and os.path.basename(k[0]) in cmd]:
                flush(key)
        elif c.name == "Read" and path and not c.is_error:
            key = (path, c.input.get("offset"), c.input.get("limit"))
            prev = calls[runs[key][-1]] if runs.get(key) else None
            if prev and prev.content_hash and c.content_hash and prev.content_hash != c.content_hash:
                flush(key)  # the file changed between reads: this read sees new content
            runs.setdefault(key, []).append(c.index)
    for key in list(runs):
        flush(key)

    # 3. edit then immediate rollback
    for c in calls:
        if c.loop_id is not None or c.is_error:
            continue
        undo = _rollback_of(c, calls)
        if undo is not None:
            add_loop("edit_rollback", str(c.input.get("file_path", "?")), [c.index, undo], undo,
                     n_after=undo - c.index)
    # 4. patching plateaus: edit -> test cycles that never raise the pass count (see plateau.py)
    from .plateau import PlateauTracker

    tracker, episode, trip = PlateauTracker(root=traj.cwd or ""), None, None

    def close_plateau() -> None:
        nonlocal episode, trip
        if episode and trip is not None:
            # calls already in another loop (an identical-failure streak) keep that label
            idx = [i for i in episode["calls"] if calls[i].loop_id is None]
            runs = [i for i in idx if calls[i].name == "Bash"]
            if runs:
                add_loop("patching_plateau", ", ".join(episode["files"]), sorted(idx), trip,
                         cycles=episode["cycles"], passed=episode["passed"], total=episode["total"])
        episode, trip = None, None

    for c in calls:
        if not c.has_result or c.refused or c.index in excused:
            continue
        before = tracker.flat
        tripped = tracker.observe(c.name, c.input, f"{c.output}\n{c.tail}", c.is_error, c.index)
        if tracker.flat < before or (before and tracker.flat == 0):
            close_plateau()
        if tripped:
            trip = c.index if trip is None else trip
            episode = {"calls": list(tracker.cycle_calls), "files": list(tracker.files), "cycles": tracker.flat,
                       "passed": tracker.last_passed, "total": tracker.last_total}
    close_plateau()
    loops.sort(key=lambda lp: lp.trip_index)
    return loops


def _slice_label(key: tuple) -> str:
    path, off, lim = key
    if off is None and lim is None:
        return str(path)
    start = int(off or 1)
    return f"{path}:{start}-{start + int(lim) - 1}" if lim else f"{path}:{start}-"


def _rollback_of(c: ToolCall, calls: list[ToolCall]) -> int | None:
    path = c.input.get("file_path")
    if c.name not in ("Edit", "Write") or not path:
        return None
    original = c.result_meta.get("originalFile")
    for d in calls[c.index + 1: c.index + 1 + ROLLBACK_WINDOW]:
        if d.is_error or d.loop_id is not None:
            continue
        if d.name == "Edit" and d.input.get("file_path") == path and c.name == "Edit":
            if (d.input.get("old_string"), d.input.get("new_string")) == (
                    c.input.get("new_string"), c.input.get("old_string")):
                return d.index
        if d.name == "Write" and d.input.get("file_path") == path and original is not None:
            if d.input.get("content") == original:
                return d.index
        if d.name == "Bash":
            m = _GIT_RESTORE.search(str(d.input.get("command", "")))
            if m and (path.endswith(m.group(2)) or m.group(2) in (".", path)):
                return d.index
    return None


# ---------------------------------------------------------------- report


def build_report(traj: Trajectory, window_minutes: int | None = None) -> LedgerReport:
    from .progress import session_progress

    loops = classify(traj)
    progress = session_progress(traj)  # of the whole session, whatever the window
    calls, turns = traj.calls, traj.turns
    stamps = [t.timestamp for t in turns if t.timestamp] + [c.timestamp for c in calls if c.timestamp]
    end = max(stamps) if stamps else None
    if window_minutes and end is not None:
        cutoff = end - timedelta(minutes=window_minutes)
        turns = [t for t in turns if t.timestamp is None or t.timestamp >= cutoff]
        keep = {t.id for t in turns}
        calls = [c for c in calls if c.turn_id in keep]
        loops = [lp for lp in loops if any(i in {c.index for c in calls} for i in lp.call_indices)]

    total = sum(t.cost_usd or 0.0 for t in turns)
    waste = sum(c.cost_usd for c in calls if c.category == "waste")
    verified = sum(c.cost_usd for c in calls if c.category == "useful" and c.label in
                   ("test_pass", "clean_edit", "clean_write", "resolved_error"))
    respond = sum(t.cost_usd or 0.0 for t in turns if not t.tool_ids)
    useful = total - waste
    t_stamps = [t.timestamp for t in turns if t.timestamp]
    start = min(t_stamps) if t_stamps else None
    hours = max(((max(t_stamps) - start).total_seconds() / 3600) if t_stamps else 0.0, 1 / 60)
    models = sorted({t.model for t in turns if t.model})
    unpriced = sorted({t.model for t in turns if t.model and t.cost_usd is None})
    origins = sorted({f"{p.origin}:{p.source}@{p.read_at}" for m in models if (p := lookup(m))})
    return LedgerReport(
        session_id=traj.session_id, path=traj.path, window_minutes=window_minutes,
        started_at=start, ended_at=end, models=models, unpriced_models=unpriced, price_origin=origins,
        turns=len(turns), tool_calls=len(calls),
        total_spend_usd=round(total, 6), useful_spend_usd=round(useful, 6),
        verified_useful_spend_usd=round(verified, 6), wasted_spend_usd=round(waste, 6),
        respond_spend_usd=round(respond, 6),
        efficiency_ratio=round(useful / total, 4) if total > 0 else 1.0,
        burn_rate_usd_per_hour=round(total / hours, 4) if total else 0.0,
        avoidable_spend_usd=round(sum(c.cost_usd for c in calls if c.category == "waste"
                                      and loops and c.index > loops[0].trip_index), 6),
        first_trip_index=loops[0].trip_index if loops else None,
        loops=loops, calls=calls, skipped_lines=traj.skipped_lines,
        claude_code_reported_cost_usd=traj.claude_code_reported_cost_usd,
        cwd=traj.cwd, testless_progress=progress,
    )


def audit_file(path: str | Path, window_minutes: int | None = None) -> LedgerReport:
    return build_report(parse_transcript(path), window_minutes)
