"""Model routing advice: tokenprice prices on the API side, berth priors on the self-host side.

What is and is not known here:
  - API prices are list prices with provenance (tokenprice feed or the built-in copy of it).
  - API latency is NOT known: no measured Claude latency is shipped, so the latency target is
    only checked against berth's predicted self-hosted TTFT, never against the API.
  - Self-host cost is berth's predicted cost per million output tokens for a replica kept full
    at the given batch. Real utilization below that raises the cost proportionally; the
    advice says so rather than hiding it.
  - Which open-weight model is "good enough" for a tier is a judgement, labelled as one.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

from .placement import estimate_frontier
from .pricing import lookup

Decision = Literal["stay_opus", "stay_sonnet", "route_haiku", "self_host"]

TIERS: dict[str, str] = {
    "trivial": "low", "low": "low", "simple": "low", "easy": "low",
    "medium": "medium", "moderate": "medium", "standard": "medium",
    "high": "high", "hard": "high", "complex": "high", "frontier": "high",
}
API_MODEL = {"low": "claude-haiku-5-5", "medium": "claude-sonnet-5-5", "high": "claude-opus-5-5"}
DECISION = {"low": "route_haiku", "medium": "stay_sonnet", "high": "stay_opus"}
# Judgement, not measurement: the smallest open-weight model in berth's table we would try first per tier.
OPEN_WEIGHT_CANDIDATE = {"low": "qwen3-30b-a3b", "medium": "llama3-70b"}


class PricedOption(BaseModel):
    model: str
    input_per_m: float | None
    output_per_m: float | None
    request_cost_usd: float | None
    source: str | None


class RoutingAdvice(BaseModel):
    task_complexity: str
    tier: str
    latency_target_ms: int
    decision: Decision
    recommended_model: str
    rationale: list[str]
    api_options: list[PricedOption]
    self_host: dict | None
    caveats: list[str]


def _priced(model: str, prompt: int, output: int) -> PricedOption:
    p = lookup(model)
    if p is None:
        return PricedOption(model=model, input_per_m=None, output_per_m=None, request_cost_usd=None, source=None)
    cost = (prompt * p.input_per_m + output * p.output_per_m) / 1e6
    return PricedOption(model=model, input_per_m=p.input_per_m, output_per_m=p.output_per_m,
                        request_cost_usd=round(cost, 6), source=f"{p.origin}: {p.source} @ {p.read_at}")


def recommend(task_complexity: str, latency_target_ms: int, prompt_tokens: int = 2000,
              output_tokens: int = 500) -> RoutingAdvice:
    tier = TIERS.get(task_complexity.strip().lower(), "medium")
    options = [_priced(m, prompt_tokens, output_tokens) for m in API_MODEL.values()]
    api = next(o for o in options if o.model == API_MODEL[tier])
    decision: Decision = DECISION[tier]  # type: ignore[assignment]
    recommended = api.model
    why = [f"complexity {task_complexity!r} maps to the {tier} tier, served by {api.model} on the API"]
    if task_complexity.strip().lower() not in TIERS:
        why.append("unrecognised complexity label; treated as medium")
    if api.request_cost_usd is not None:
        opus = next(o for o in options if o.model == API_MODEL["high"])
        if opus.request_cost_usd and api.model != opus.model:
            why.append(f"{api.model} costs {api.request_cost_usd / opus.request_cost_usd:.0%} of "
                       f"{opus.model} per {prompt_tokens}+{output_tokens}-token request at list price")

    self_host = None
    cand = OPEN_WEIGHT_CANDIDATE.get(tier)
    if cand:
        fr = estimate_frontier(cand, prompt_tokens, output_tokens, latency_target_ms)
        best = next((p for p in fr.placements if p.accelerator == fr.recommended), None)
        self_host = {"open_weight_model": cand, "engine": fr.engine, "basis": fr.basis,
                     "recommended_accelerator": fr.recommended,
                     "cost_per_m_served_tokens_usd": best.cost_per_m_served_tokens_usd if best else None,
                     "p95_ttft_ms": best.p95_ttft_ms if best else None}
        if best and api.output_per_m and best.cost_per_m_served_tokens_usd is not None:
            ratio = best.cost_per_m_served_tokens_usd / api.output_per_m
            self_host["cost_vs_api_output_price"] = round(ratio, 3)
            if ratio < 0.5:
                decision, recommended = "self_host", f"{cand} on {best.accelerator}"
                why.append(f"berth predicts {cand} on {best.accelerator} at "
                           f"${best.cost_per_m_served_tokens_usd:.3f}/M output tokens inside "
                           f"{latency_target_ms} ms TTFT, {ratio:.0%} of {api.model}'s output price, "
                           "if the replica is kept full")
            else:
                why.append(f"self-hosting {cand} is predicted at {ratio:.0%} of {api.model}'s output price: "
                           "not cheap enough to justify running infrastructure")
        elif fr.recommended is None:
            why.append(f"no accelerator is predicted to serve {cand} inside {latency_target_ms} ms TTFT")
    else:
        why.append("no open-weight model in berth's table is treated as a substitute for the top tier")
    return RoutingAdvice(
        task_complexity=task_complexity, tier=tier, latency_target_ms=latency_target_ms, decision=decision,
        recommended_model=recommended, rationale=why, api_options=options, self_host=self_host,
        caveats=[
            "API latency is not modelled: no measured Claude latency is shipped with this tool",
            "self-host figures are berth roofline predictions at full batch utilization, not measurements",
            "the open-weight substitute per tier is a judgement call; check quality on your own tasks",
        ],
    )
