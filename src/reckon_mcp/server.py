"""reckon-mcp: the MCP server.

    resource  reckon://session/current/health
    tool      audit_agent_trajectory(window_minutes=30)
    tool      recommend_model_routing(task_complexity, latency_target_ms)
    tool      estimate_deployment_frontier(model, prompt_tokens, output_tokens, sla_ttft_ms)

"Current session" is the transcript named by RECKON_TRANSCRIPT, else the most
recently modified JSONL under CLAUDE_TRANSCRIPT_DIR (default
~/.claude/projects). Claude Code appends to the live session's transcript on
every turn, so the most recent file is the session calling the server.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from mcp.server.fastmcp import FastMCP

from .brief import build_brief
from .ledger import LedgerReport, _runs_tests, audit_file, latest_transcript, parse_transcript
from .placement import estimate_frontier
from .plateau import PLATEAU_CYCLES, PlateauTracker
from .pricing import tokenprice_available
from .routing import recommend

mcp = FastMCP("reckon-mcp")

HEALTH_WINDOW_MIN = 30


def current_transcript() -> Path | None:
    pinned = os.environ.get("RECKON_TRANSCRIPT")
    if pinned and Path(pinned).is_file():
        return Path(pinned)
    return latest_transcript()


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


def main() -> None:
    mcp.run()  # stdio


if __name__ == "__main__":
    main()
