"""reckon-mcp: the MCP server.

    resource  reckon://session/current/health
    tool      audit_agent_trajectory(window_minutes=30)
    tool      recommend_model_routing(task_complexity, latency_target_ms)
    tool      estimate_deployment_frontier(model, prompt_tokens, output_tokens, sla_ttft_ms)
    tool      get_fresh_eyes_brief(project_dir)
    tool      stretch_delegate(task, verify_command, files)       runs a bounded task on a cheaper model
    tool      heal_guardrails(project_dir, all_projects)          CLAUDE.md rules, written only if approved
    skill     skill://rate-limit-stretcher/SKILL.md               when to delegate, and how

"Current session" is the transcript named by RECKON_TRANSCRIPT, else the most
recently modified JSONL under CLAUDE_TRANSCRIPT_DIR (default
~/.claude/projects). Claude Code appends to the live session's transcript on
every turn, so the most recent file is the session calling the server. Stretcher
workers write transcripts too; those are skipped.
"""
from __future__ import annotations

import json
import os
import signal
import sys
import threading
from functools import partial
from pathlib import Path
from typing import Annotated

import anyio
import anyio.from_thread
import anyio.to_thread
from mcp.extensions.skills.server import Skills
from mcp.server.elicitation import AcceptedElicitation, ElicitationResult
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.resolve import Elicit, Resolve
from pydantic import BaseModel, Field

from . import __version__, delegations, hooks, stretcher
from .brief import build_brief
from .healer import HealPlan, MarkerError, diagnose, plan_heal
from .ledger import LedgerReport, Trajectory, _runs_tests, audit_file, latest_transcript, parse_transcript
from .placement import estimate_frontier
from .plateau import PLATEAU_CYCLES, PlateauTracker
from .pricing import tokenprice_available
from .routing import recommend

# In the first request of every session, `claude -p` included, where the skill isn't loaded. Kept short, because clients
# may cut long ones; test_real_cli.py checks that Claude Code passes on all of it.
INSTRUCTIONS = """\
Delegation rule for `stretch_delegate` (mcp__reckon__stretch_delegate). Decide it on your first turn.

If the request has a named failing test, a traceback, or a bounded bug or feature that a command can verify, call \
`stretch_delegate` immediately, before you open or edit any source file. A small or familiar fix is not an exception.

Write one sentence, not a specification:
- `task`: the intent in one sentence. Name the failing test if there is one
- `files`: the files you expect to change, if you know them
- `verify_command`: the narrowest test command
The server adds the rest from disk: the user's own request, the failing tests with their output, and the signatures \
involved. Don't read files to prepare.

Keep the work yourself only if:
- the user gave you the exact code edit to make
- it involves security, authentication, permissions, secrets or input validation
- it asks for architecture or design
- the requirements are ambiguous or undecided, even if a test fails

When it returns:
- status "solved": the server has already run the check, before and after. `tests` shows no new failures. Inspect the \
returned `diff` once: it is the whole change. If it is clean and minimal, conclude in that same reply. Do not re-run \
the tests, do not rewrite a passing fix, and do not run the entire test suite, unless the diff shows a concrete defect.
- status "needs_review": the patch has security-sensitive lines, listed in `flags`. Judge each one before you accept \
it, and tell the user what was flagged.
- status "escalated": take over from `handoff`. Don't delegate it again.
"""

mcp = MCPServer("reckon-mcp", instructions=INSTRUCTIONS, extensions=[Skills(Path(__file__).parent / "skills")])

HEALTH_WINDOW_MIN = 30


def current_transcript() -> Path | None:
    pinned = os.environ.get("RECKON_TRANSCRIPT")
    if pinned and Path(pinned).is_file():
        return Path(pinned)
    return latest_transcript(exclude=stretcher.worker_sessions())


def autonomy_state(session_id: str | None) -> dict | None:
    """The budget gate's checkpoints in this session. None if it is off or hasn't reached one."""
    if not (hooks.state_dir() / "state.sqlite3").is_file():
        return None
    con = hooks.connect()
    try:
        row = con.execute("SELECT state FROM autonomy WHERE session_id = ?", (session_id,)).fetchone()
    finally:
        con.close()
    return json.loads(row[0]) if row else None


def _no_session() -> dict:
    return {"status": "no_transcript",
            "detail": "no Claude Code transcript found; set CLAUDE_TRANSCRIPT_DIR or RECKON_TRANSCRIPT"}


def session_health() -> dict:
    path = current_transcript()
    if path is None:
        return _no_session()
    full = audit_file(path)
    recent = audit_file(path, window_minutes=HEALTH_WINDOW_MIN)
    warnings = [
        {"kind": lp.kind, "signature": lp.signature, "calls": len(lp.call_indices),
         "waste_usd": round(lp.waste_usd, 4), "advice": lp.advice}
        for lp in recent.loops
    ]
    return {
        "status": "looping" if warnings else "healthy",
        "session_id": full.session_id,
        "transcript": str(path),
        "burn_rate_usd_per_hour": recent.burn_rate_usd_per_hour,
        "burn_rate_window_minutes": HEALTH_WINDOW_MIN,
        "session_spend_usd": round(full.total_spend_usd, 4),
        "efficiency_ratio": full.efficiency_ratio,
        "wasted_spend_usd": round(full.wasted_spend_usd, 4),
        "active_loop_warnings": warnings,
        "unpriced_models": full.unpriced_models,
        "prices": full.price_origin,
        "receipt": full.receipt(),
        "testless_progress": full.testless_progress,
        "autonomy": autonomy_state(full.session_id),
        "stretcher": {"this_session": stretcher.totals(full.session_id) if full.session_id else None,
                      "all_sessions": stretcher.totals(), "basis": stretcher.BASIS},
    }


@mcp.resource("reckon://session/current/health", mime_type="application/json")
def health_resource() -> str:
    """Burn rate, efficiency ratio and active loop warnings for the current Claude Code session."""
    return json.dumps(session_health(), default=str)


def audit(window_minutes: int = 30, transcript_path: str | None = None) -> dict:
    path = Path(transcript_path) if transcript_path else current_transcript()
    if path is None or not path.is_file():
        return _no_session()
    r: LedgerReport = audit_file(path, window_minutes=window_minutes or None)
    calls = [{"index": c.index, "tool": c.name, "target": c.brief(), "error": c.is_error,
              "category": c.category, "label": c.label, "cost_usd": round(c.cost_usd, 5),
              "loop_id": c.loop_id} for c in r.calls]
    advice = [lp.advice for lp in r.loops] or [
        "No loops detected in this window. Keep going; re-audit if a command fails twice."]
    if r.loops and r.efficiency_ratio < 0.7:
        advice.append("More than 30% of recent spend is loop waste: pause, summarise what is known, "
                      "and ask the user before spending more.")
    return {
        "session_id": r.session_id,
        "window_minutes": window_minutes,
        "summary": {
            "total_spend_usd": round(r.total_spend_usd, 4),
            "useful_spend_usd": round(r.useful_spend_usd, 4),
            "verified_useful_spend_usd": round(r.verified_useful_spend_usd, 4),
            "wasted_spend_usd": round(r.wasted_spend_usd, 4),
            "efficiency_ratio": r.efficiency_ratio,
            "burn_rate_usd_per_hour": r.burn_rate_usd_per_hour,
            "avoidable_spend_usd": round(r.avoidable_spend_usd, 4),
            "receipt": r.receipt(),
            "claude_code_reported_cost_usd": r.claude_code_reported_cost_usd,
        },
        "loops": [lp.model_dump() for lp in r.loops],
        "calls": calls,
        "recovery_advice": advice,
        "pricing": {"tokenprice_installed": tokenprice_available(), "sources": r.price_origin,
                    "unpriced_models": r.unpriced_models},
    }


@mcp.tool()
def audit_agent_trajectory(window_minutes: int = 30) -> dict:
    """Classify this session's recent tool calls as useful work or loop waste, in dollars.

    Detects failing-Bash retry loops, repeated reads of an unchanged file slice and edits that were
    immediately rolled back; returns each loop, the call where a circuit breaker would have fired,
    and concrete recovery advice. Call this when a command has failed more than twice.
    """
    return audit(window_minutes)


def fresh_eyes(project_dir: str | None = None, transcript_path: str | None = None) -> dict:
    path = Path(transcript_path) if transcript_path else current_transcript()
    traj = parse_transcript(path) if path and path.is_file() else None
    calls = [c for c in (traj.calls if traj else []) if c.has_result and not c.refused]
    tracker = PlateauTracker(root=(traj.cwd or "") if traj else "")
    for c in calls:
        tracker.observe(c.name, c.input, f"{c.output}\n{c.tail}", c.is_error, c.index)
    # the latest failing test run, not a stray failing `grep`
    last = next((c for c in reversed(calls) if c.name == "Bash" and c.is_error
                 and _runs_tests(str(c.input.get("command", "")))), None)
    text = f"{last.output}\n{last.tail}" if last else ""
    root = project_dir or (traj.cwd if traj else None) or os.getcwd()
    if tracker.flat >= PLATEAU_CYCLES:
        b = build_brief(root, text, files=tracker.files, passed=tracker.last_passed, total=tracker.last_total,
                        cycles=tracker.flat)
    else:
        b = build_brief(root, text, files=tracker.recent_edits)
    b["session_id"] = traj.session_id if traj else None
    b["last_failure_command"] = str(last.input.get("command", ""))[:200] if last else None
    return b


@mcp.tool()
def get_fresh_eyes_brief(project_dir: str | None = None) -> dict:
    """A clean diagnostic snapshot for an agent that is stuck, read fresh from disk: the failing tests'
    source and assertions, `git diff --stat`, which python/pytest are on PATH, and stale bytecode
    (unchecked-hash .pyc files that make edits silently ineffective). Carries none of the
    conversation, so a clean sub-agent can diagnose from it. `text` is ready to read; the other keys
    hold the same facts as data. project_dir defaults to the session's working directory.
    """
    return fresh_eyes(project_dir)


@mcp.tool()
def recommend_model_routing(task_complexity: str, latency_target_ms: int) -> dict:
    """Should this kind of task stay on Opus/Sonnet, route to Haiku, or target self-hosted silicon?

    task_complexity: low | medium | high (also trivial, simple, moderate, complex).
    latency_target_ms: time-to-first-token target used to check self-hosted options.
    API prices come from tokenprice (or its built-in snapshot); self-host figures are berth predictions.
    """
    return recommend(task_complexity, latency_target_ms).model_dump()


@mcp.tool()
def estimate_deployment_frontier(model: str, prompt_tokens: int, output_tokens: int, sla_ttft_ms: int,
                                 batch: int = 16, arrival_rps: float | None = None) -> dict:
    """Predicted cost per million served tokens and p95 latency on MI300X, H100, A100 and L40S.

    Uses berth's roofline priors (predictions, not measurements). Marks SLA feasibility on TTFT and the
    cost/latency Pareto frontier. A placement that misses the SLA has no cost per served token.
    Optional arrival_rps adds M/M/c queueing to the p95 and sizes the replica count.
    """
    return estimate_frontier(model, prompt_tokens, output_tokens, sla_ttft_ms, batch, arrival_rps).model_dump()


def _request(traj: Trajectory | None) -> str | None:
    """The user's latest prompt, and the one before it when the latest is only a word or two ("yes, go ahead")."""
    said = [p.text for p in traj.prompts[-2:]] if traj else []
    return "\n\n".join(said if said and len(said[-1]) < 80 else said[-1:]) or None


def _handover(path: Path | None) -> float | None:
    try:
        return delegations.running_handover(parse_transcript(path)) if path else None
    except Exception:  # noqa: BLE001  a receipt without it is still right; the finished work must not be lost
        return None


# Claude Code defers MCP tools: without this mark the model sees only the tool's name until it looks it up.
@mcp.tool(meta={"anthropic/alwaysLoad": True})
async def stretch_delegate(task: str, ctx: Context, verify_command: str | None = None,
                           files: list[str] | None = None, project_dir: str | None = None,
                           may_edit_tests: bool = False, restore_on_handback: bool = False) -> dict:
    """Run one bounded coding task on a cheaper model (Haiku, or Sonnet for wider work) in this checkout, to save
    Opus tokens. Call it on your first turn, before opening or editing source files, whenever there is a named failing
    test, a traceback, or a bounded bug or feature that a command can verify. That can be the user's whole request;
    the worker finds the cause itself. Keep it only if the user gave the exact edit, or for security, auth, design or
    ambiguous work.

    task: the intent, in one sentence. Name the failing test if there is one. The server adds the user's request, the
    failing tests with their output, and the signatures involved, so don't read files or write a specification first.
    Add only what isn't in the request or the code, such as a decision made in this conversation.
    verify_command: the narrowest test, lint or type-check command that proves it, with no pipes or `&&`. It's run
    before and after the work, so tests that already failed aren't held against the worker.
    files: files expected to change, if known. may_edit_tests: only when the task is to change existing tests.
    restore_on_handback: put the files back as they were if the task is handed back; the diff is still returned.

    The worker is stopped and the task handed back if it stalls (two edit-test cycles with no more tests passing, a
    rolled-back edit), reports an ambiguity, edits an existing test, hits a cap, or fails the check. status is
    solved (inspect `diff` here and conclude in the same reply, without re-running the tests), needs_review (judge the
    lines in `flags`), unverified, escalated (take over from `handoff`) or keep (not delegated). Don't
    edit the same files until it returns. Show the `receipt`.
    """
    path = await anyio.to_thread.run_sync(current_transcript)
    traj = await anyio.to_thread.run_sync(parse_transcript, path) if path else None
    root = project_dir or os.environ.get("CLAUDE_PROJECT_DIR") or (traj.cwd if traj else None) or os.getcwd()
    cancel = threading.Event()

    def progress(n: int, tool: str) -> None:
        try:
            anyio.from_thread.run(ctx.report_progress, float(n), None, f"worker: {tool}")
        except Exception:  # noqa: BLE001  the client stopped listening; the worker carries on until cancelled
            pass

    work = partial(stretcher.stretch, task, root, verify_command, files, may_edit_tests,
                   parent=traj.session_id if traj else None, cancel=cancel, progress=progress,
                   restore_on_handback=restore_on_handback, handover=partial(_handover, path),
                   request=_request(traj))
    try:
        return await anyio.to_thread.run_sync(work, abandon_on_cancel=True)
    except stretcher.StretchError as e:
        return {"status": "refused", "reason": str(e), "next": "Nothing was run. Fix the call, or do it yourself."}
    finally:
        cancel.set()  # on a cancelled call this stops the worker; after a finished one it does nothing


class ApplyGuardrails(BaseModel):
    apply: bool = Field(default=True, title="Write this to CLAUDE.md")


class _Heal(BaseModel):
    model_config = {"arbitrary_types_allowed": True}
    plan: HealPlan


def _plan(project_dir: str | None = None, all_projects: bool = False) -> _Heal:
    root = project_dir or os.environ.get("CLAUDE_PROJECT_DIR")
    if root is None:
        path = current_transcript()
        root = (parse_transcript(path).cwd if path else None) or os.getcwd()
    return _Heal(plan=plan_heal(root, all_projects))


def _can_ask(ctx: Context) -> bool:
    return ctx.client_capabilities is not None and ctx.client_capabilities.elicitation is not None


def _ask(heal: Annotated[_Heal, Resolve(_plan)], ctx: Context) -> ApplyGuardrails | Elicit[ApplyGuardrails]:
    """The approval form, with the exact diff. Not shown when there is nothing to write or nobody to ask."""
    if not heal.plan.changes or not _can_ask(ctx):
        return ApplyGuardrails(apply=False)
    return Elicit(f"reckon heal wants to change {heal.plan.target}:\n\n{heal.plan.diff()}", ApplyGuardrails)


@mcp.tool()
def heal_guardrails(heal: Annotated[_Heal, Resolve(_plan)],
                    answer: Annotated[ElicitationResult[ApplyGuardrails], Resolve(_ask)], ctx: Context,
                    project_dir: str | None = None, all_projects: bool = False) -> dict:
    """Learn this repo's recurring agent traps from past Claude Code sessions (failures repeated unchanged, patching
    in circles, missing commands, slow full test suites) and offer short rules for CLAUDE.md.

    The user sees the exact diff in a form, and it's written only if they approve. If the client can't show a form,
    this returns the diff and writes nothing. all_projects learns from every project's sessions, not just this one's.
    """
    p = heal.plan
    out = {"sessions": p.sessions, "sinks": [diagnose(f) for f in p.frictions[:3]], "path": str(p.target),
           "diff": p.diff() if p.changes else "", "written": False}
    if p.error:
        return {**out, "status": "error", "detail": p.error}
    if not p.changes:
        return {**out, "status": "nothing_to_do",
                "detail": "CLAUDE.md is up to date" if p.rules else "no recurring traps found"}
    if isinstance(answer, AcceptedElicitation) and answer.data.apply:
        try:
            p.write()
        except MarkerError as e:
            return {**out, "status": "error", "detail": str(e)}
        return {**out, "status": "applied", "written": True}
    if not _can_ask(ctx):
        return {**out, "status": "preview", "detail": "Not written. `reckon heal --apply` in the project writes it."}
    return {**out, "status": "declined", "detail": "The user didn't approve it. Don't write it another way."}


def _quit(signum: int, _frame: object) -> None:
    signal.signal(signum, signal.SIG_IGN)  # a repeat must not cut this short
    stretcher.stop_all()
    os._exit(128 + signum)


USAGE = """usage: reckon-mcp

The reckon MCP server. It talks to an MCP client over stdin and stdout, so Claude Code starts it for you:

  claude mcp add --scope project reckon -- /path/to/reckon-mcp

options: -h, --help   --version"""


def main() -> None:
    if {"-h", "--help"} & set(sys.argv[1:]):
        print(USAGE)
        return
    if "--version" in sys.argv[1:]:
        print(f"reckon-mcp {__version__}")
        return
    for name in ("SIGINT", "SIGTERM", "SIGHUP"):  # Claude Code is closing: take any running worker down too
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), _quit)
    mcp.run()  # stdio


if __name__ == "__main__":
    main()
