import json
import sys

import anyio
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import reckon_mcp
from reckon_mcp import server
from reckon_mcp.placement import ACCELERATORS, estimate_frontier, resolve_model
from reckon_mcp.routing import recommend
from reckon_mcp.synthetic import bash_retry_loop, clean_feature


def test_health_without_transcript():
    assert server.session_health()["status"] == "no_transcript"


def test_health_reports_loop(tmp_path):
    bash_retry_loop().write(tmp_path / "projects" / "p" / "a.jsonl")
    h = server.session_health()
    assert h["status"] == "looping"
    assert h["active_loop_warnings"][0]["kind"] == "bash_retry"
    assert 0 < h["efficiency_ratio"] < 1
    assert h["burn_rate_usd_per_hour"] > 0
    assert h["receipt"].startswith("Reckon Summary: $")


def test_audit_tool_shapes(tmp_path):
    clean_feature().write(tmp_path / "projects" / "p" / "a.jsonl")
    out = server.audit_agent_trajectory(window_minutes=30)
    assert out["summary"]["wasted_spend_usd"] == 0
    assert out["loops"] == []
    assert len(out["calls"]) == 5
    assert out["recovery_advice"][0].startswith("No loops")
    json.dumps(out, default=str)


def test_frontier_marks_sla_and_pareto():
    f = estimate_frontier("llama3-70b", 1024, 256, sla_ttft_ms=800)
    assert {p.accelerator for p in f.placements} == set(ACCELERATORS)
    assert "not measured" in f.basis
    ok = [p for p in f.placements if p.meets_sla]
    assert ok and any(p.on_pareto_frontier for p in ok)
    assert f.recommended == min(ok, key=lambda p: p.cost_per_m_served_tokens_usd).accelerator
    for p in f.placements:
        if not p.meets_sla:
            assert p.cost_per_m_served_tokens_usd is None and not p.on_pareto_frontier


def test_frontier_tight_sla_has_no_cost():
    f = estimate_frontier("llama3-70b", 8000, 256, sla_ttft_ms=50)
    assert f.recommended is None
    assert all(p.cost_per_m_served_tokens_usd is None for p in f.placements)


def test_frontier_queueing_adds_wait():
    base = estimate_frontier("llama3-8b", 512, 128, 2000)
    q = estimate_frontier("llama3-8b", 512, 128, 2000, arrival_rps=40)
    assert "M/M/c" in q.latency_basis
    b = {p.accelerator: p for p in base.placements}
    for p in q.placements:
        if p.meets_sla:
            assert p.p95_ttft_ms >= b[p.accelerator].p95_ttft_ms
            assert p.replicas >= 1


def test_frontier_vendored_matches_berth():
    from reckon_mcp import placement
    berth_est, *_ = placement._berth()
    for hw in ACCELERATORS.values():
        a = berth_est("llama3-70b", hw, 1024, 256, 16)
        b = placement._vendored_estimate("llama3-70b", hw, 1024, 256, 16)
        assert a["feasible"] == b["feasible"]
        if a["feasible"]:
            assert a["cost_per_mtok"] == pytest.approx(b["cost_per_mtok"], rel=1e-9)
            assert a["ttft_ms"] == pytest.approx(b["ttft_ms"], rel=1e-9)


def test_frontier_falls_back_without_berth(monkeypatch):
    monkeypatch.setitem(sys.modules, "berth", None)
    monkeypatch.setitem(sys.modules, "berth.estimate", None)
    f = estimate_frontier("llama3-8b", 512, 128, 1000)
    assert f.engine.startswith("vendored")
    assert f.recommended is not None


def test_unknown_model_lists_known():
    f = estimate_frontier("gpt-imaginary", 10, 10, 100)
    assert f.placements == [] and "llama3-8b" in f.note
    assert resolve_model("meta-llama/Llama-3-70B-Instruct", {"llama3-70b", "llama3-8b"}) == "llama3-70b"


def test_routing_tiers():
    assert recommend("high", 1000).decision == "stay_opus"
    assert recommend("medium", 1000).decision in ("stay_sonnet", "self_host")
    low = recommend("low", 1000)
    assert low.decision in ("route_haiku", "self_host")
    assert any("not modelled" in c for c in low.caveats)
    assert recommend("trivial", 10).decision == "route_haiku"  # 10 ms TTFT: no self-host option fits
    assert recommend("banana", 1000).tier == "medium"


def test_stdio_server_lists_resource_and_tools(tmp_path):
    async def go():
        params = StdioServerParameters(command=sys.executable, args=["-m", "reckon_mcp.server"],
                                       env={"CLAUDE_TRANSCRIPT_DIR": str(tmp_path / "projects"),
                                            "RECKON_PRICES": "builtin"})
        async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
            await s.initialize()
            tools = {t.name for t in (await s.list_tools()).tools}
            res = {str(x.uri) for x in (await s.list_resources()).resources}
            call = await s.call_tool("estimate_deployment_frontier",
                                     {"model": "llama3-8b", "prompt_tokens": 512, "output_tokens": 128,
                                      "sla_ttft_ms": 1000})
            health = await s.read_resource("reckon://session/current/health")
            return tools, res, call, health

    tools, res, call, health = anyio.run(go)
    assert tools == {"audit_agent_trajectory", "recommend_model_routing", "estimate_deployment_frontier",
                     "get_fresh_eyes_brief", "stretch_delegate", "heal_guardrails"}
    assert res == {"reckon://session/current/health", "skill://rate-limit-stretcher/SKILL.md"}
    assert not call.is_error
    assert json.loads(health.contents[0].text)["status"] == "no_transcript"


def test_help_and_version_return_instead_of_waiting_for_a_client(monkeypatch, capsys):
    monkeypatch.setattr(server.mcp, "run", lambda: pytest.fail("it started the server"))
    for flag, text in (("--help", "usage: reckon-mcp"), ("--version", f"reckon-mcp {reckon_mcp.__version__}")):
        monkeypatch.setattr(sys, "argv", ["reckon-mcp", flag])
        server.main()
        assert text in capsys.readouterr().out
