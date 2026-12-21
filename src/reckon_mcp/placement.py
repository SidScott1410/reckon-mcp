"""Deployment frontier from berth's roofline priors.

Everything in this module is a PREDICTION. berth (pip: berth-placement) is a
closed-form roofline: peak specs, two achievable-efficiency factors per device
and a representative on-demand $/hour. Nothing here was measured on this
machine. Results carry `basis` so no caller can mistake them for measurements.

When berth is installed its own estimator, fleet and model tables are used.
When it is not (or its API has moved), a vendored copy of the same priors and
formulas below is used and `engine` says "vendored". The vendored copy covers
the four accelerators and the dense/MoE/MLA models this server exposes; it
omits berth's queueing-based fleet sizing, calibration and drift layers.

Latency: berth's base estimate is a service time (TTFT = fixed overhead +
prefill compute; per-token decode time from the binding roof). With no arrival
rate there is no queue, so p95 equals the service time and `latency_basis`
says so. Given `arrival_rps`, the fleet is treated as M/M/c over batch slots
(berth's queueing model) and the p95 queueing wait is added to TTFT.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from pydantic import BaseModel

ACCELERATORS: dict[str, str] = {"MI300X": "mi300x", "H100": "h100-sxm", "A100": "a100-80g", "L40S": "l40s"}
BASIS = "berth roofline prior: predicted from public specs and assumed efficiencies, not measured"


# ---------------------------------------------------------------- vendored priors (berth 0.8.0)


@dataclass(frozen=True)
class _Hw:
    name: str
    peak_tflops: float
    hbm_bw_tbs: float
    mem_gb: float
    base_price_hr: float
    mfu: float = 0.50
    bw_eff: float = 0.75
    kv_bw_ladder: dict | None = None
    prefill_overhead_ms: float = 0.0
    tp_eff: float = 0.85
    fp8_tflops: float | None = None

    def peak_for(self, bpp: float) -> float:
        return self.fp8_tflops if (bpp <= 1.0 and self.fp8_tflops) else self.peak_tflops


@dataclass(frozen=True)
class _Model:
    name: str
    total_b: float
    active_b: float
    n_layers: int
    n_kv_heads: int
    head_dim: int
    n_heads: int
    attn: str = "gqa"
    kv_lora_rank: int = 0
    qk_rope_head_dim: int = 0
    bytes_per_param: float = 2.0
    bytes_per_kv: float = 2.0

    @property
    def kv_bytes_per_token(self) -> float:
        if self.attn == "mla":
            return self.n_layers * (self.kv_lora_rank + self.qk_rope_head_dim) * self.bytes_per_kv
        return 2 * self.n_layers * self.n_kv_heads * self.head_dim * self.bytes_per_kv


_FLEET = {h.name: h for h in [
    _Hw("h100-sxm", 989, 3.35, 80, 3.20, fp8_tflops=1979),
    _Hw("mi300x", 1307, 5.30, 192, 2.80, mfu=0.35, bw_eff=0.65, fp8_tflops=2615,
        kv_bw_ladder={1: 3393.0, 4: 3854.0, 8: 1950.0, 12: 872.0, 16: 633.0, 20: 366.0, 24: 479.0}),
    _Hw("a100-80g", 312, 2.00, 80, 1.40),
    _Hw("l40s", 362, 0.864, 48, 0.95, fp8_tflops=724),
]}
_MODELS = {m.name: m for m in [
    _Model("llama3-8b", 8, 8, 32, 8, 128, 32),
    _Model("llama3-70b", 70, 70, 80, 8, 128, 64),
    _Model("mixtral-8x7b", 46.7, 12.9, 32, 8, 128, 32),
    _Model("qwen3-30b-a3b", 30.5, 3.3, 48, 4, 128, 32),
    _Model("qwen3-235b-moe", 235, 22, 94, 4, 128, 64),
    _Model("deepseek-v3", 671, 37, 61, 128, 128, 128, "mla", 512, 64),
    _Model("deepseek-v2-lite", 15.7, 2.4, 27, 16, 128, 16, "mla", 512, 64),
]}


def _kv_gbs(ladder: dict | None, batch: int, default: float) -> float:
    if not ladder:
        return default
    pts = sorted(ladder)
    if batch <= pts[0]:
        return ladder[pts[0]]
    if batch >= pts[-1]:
        return ladder[pts[-1]]
    for lo, hi in zip(pts, pts[1:], strict=False):
        if lo <= batch <= hi:
            return ladder[lo] + (batch - lo) / (hi - lo) * (ladder[hi] - ladder[lo])
    return default


def _vendored_estimate(model: str, hw_name: str, prompt: int, output: int, batch: int) -> dict:
    m, hw = _MODELS[model], _FLEET[hw_name]
    ctx = prompt + output // 2
    d_attn = m.n_heads * m.head_dim
    prefill_flops = 2.0 * m.active_b * 1e9 * prompt + 2.0 * m.n_layers * prompt ** 2 * d_attn
    decode_flops = 2.0 * m.active_b * 1e9 + 4.0 * m.n_layers * ctx * d_attn
    kv_total = batch * ctx * m.kv_bytes_per_token
    weight_bytes = m.total_b * 1e9 * m.bytes_per_param
    n_dev = max(1, math.ceil((weight_bytes + kv_total) / (hw.mem_gb * 1e9 * 0.90)))
    if n_dev > 8:
        return {"feasible": False, "reason": f"needs {n_dev} devices (>8/node)"}
    tp = hw.tp_eff ** math.log2(n_dev) if n_dev > 1 else 1.0
    eff_flops = n_dev * hw.peak_for(m.bytes_per_param) * 1e12 * hw.mfu * tp
    eff_bw = n_dev * hw.hbm_bw_tbs * 1e12 * hw.bw_eff * tp
    kv_bw = n_dev * _kv_gbs(hw.kv_bw_ladder, batch, hw.hbm_bw_tbs * 1e3 * hw.bw_eff) * 1e9 * tp
    compute_t = batch * decode_flops / eff_flops
    memory_t = m.active_b * 1e9 * m.bytes_per_param / eff_bw + kv_total / kv_bw
    step = max(compute_t, memory_t)
    tps = batch / step
    price = n_dev * hw.base_price_hr
    return {"feasible": True, "n_devices": n_dev, "ttft_ms": hw.prefill_overhead_ms + prefill_flops / eff_flops * 1e3,
            "tpot_ms": step * 1e3, "tokens_per_s": tps, "replica_price_hr": price,
            "cost_per_mtok": price / (tps * 3600) * 1e6, "bound": "compute" if compute_t >= memory_t else "memory"}


def _vendored_erlang_c(c: int, a: float) -> float:
    if a >= c:
        return 1.0
    b = 1.0
    for k in range(1, c + 1):
        b = a * b / (k + a * b)
    rho = a / c
    return b / (1.0 - rho * (1.0 - b))


# ---------------------------------------------------------------- engine selection


def _berth():
    """(estimate_fn, erlang_c, model_keys, engine_name). Prefers the installed berth."""
    try:
        from berth.estimate import estimate as b_est
        from berth.queueing import erlang_c as b_erlang
        from berth.silicon import FLEET
        from berth.workload import MODELS, WorkloadSpec, profile

        def est(model: str, hw_name: str, prompt: int, output: int, batch: int) -> dict:
            sig = profile(WorkloadSpec(model=MODELS[model], avg_prompt_tokens=prompt,
                                       avg_output_tokens=output, target_batch=batch))
            hw = FLEET[hw_name]
            e = b_est(sig, hw, hw.base_price_hr)
            if not e.feasible:
                return {"feasible": False, "reason": e.reason}
            return {"feasible": True, "n_devices": e.n_devices, "ttft_ms": e.ttft_ms, "tpot_ms": e.tpot_ms,
                    "tokens_per_s": e.tokens_per_s, "replica_price_hr": e.replica_price_hr,
                    "cost_per_mtok": e.cost_per_mtok, "bound": e.bound}

        from importlib.metadata import version
        return est, b_erlang, set(MODELS), f"berth-placement {version('berth-placement')}"
    except Exception:  # noqa: BLE001  absent, or an API that moved: fall back to the vendored priors
        return _vendored_estimate, _vendored_erlang_c, set(_MODELS), "vendored berth 0.8.0 priors"


def resolve_model(name: str, known: set[str]) -> str | None:
    k = name.strip().lower().replace("_", "-").replace(".", "-")
    k = k.rsplit("/", 1)[-1]
    for suffix in ("-instruct", "-chat", "-hf"):
        k = k.removesuffix(suffix)
    k = k.replace("llama-3-1-", "llama3-").replace("llama-3-", "llama3-").replace("meta-llama3", "llama3")
    if k in known:
        return k
    hits = [m for m in known if m in k or k in m]
    return hits[0] if len(hits) == 1 else None


# ---------------------------------------------------------------- frontier


class Placement(BaseModel):
    accelerator: str
    berth_key: str
    feasible: bool
    reason: str = ""
    n_devices: int = 0
    replicas: int = 0
    ttft_ms: float | None = None
    tpot_ms: float | None = None
    p95_ttft_ms: float | None = None
    p95_latency_ms: float | None = None
    tokens_per_s_per_replica: float | None = None
    fleet_price_hr: float | None = None
    cost_per_m_served_tokens_usd: float | None = None
    bound: str = ""
    meets_sla: bool = False
    on_pareto_frontier: bool = False


class Frontier(BaseModel):
    model: str
    berth_model: str | None
    prompt_tokens: int
    output_tokens: int
    sla_ttft_ms: int
    batch: int
    arrival_rps: float | None
    engine: str
    basis: str = BASIS
    latency_basis: str
    placements: list[Placement]
    recommended: str | None
    note: str = ""


def _p95_wait_s(erlang, c: int, mu: float, lam: float) -> float:
    pc = erlang(c, lam / mu)
    if pc >= 1.0:
        return math.inf
    return 0.0 if pc <= 0.05 else math.log(pc / 0.05) / (c * mu - lam)


def estimate_frontier(model: str, prompt_tokens: int, output_tokens: int, sla_ttft_ms: int,
                      batch: int = 16, arrival_rps: float | None = None) -> Frontier:
    est, erlang, known, engine = _berth()
    key = resolve_model(model, known)
    lat_basis = ("p95 = TTFT + p95 M/M/c queueing wait over batch slots, + output x TPOT"
                 if arrival_rps else "no arrival rate given: p95 = single-request service time, no queueing")
    if key is None:
        return Frontier(model=model, berth_model=None, prompt_tokens=prompt_tokens, output_tokens=output_tokens,
                        sla_ttft_ms=sla_ttft_ms, batch=batch, arrival_rps=arrival_rps, engine=engine,
                        latency_basis=lat_basis, placements=[], recommended=None,
                        note=f"unknown model {model!r}; berth has priors for: {', '.join(sorted(known))}")
    out: list[Placement] = []
    for label, hw in ACCELERATORS.items():
        try:
            e = est(key, hw, prompt_tokens, output_tokens, batch)
        except Exception as exc:  # noqa: BLE001  e.g. a sparse-attention model berth refuses
            e = {"feasible": False, "reason": str(exc)}
        if not e["feasible"]:
            out.append(Placement(accelerator=label, berth_key=hw, feasible=False, reason=e["reason"]))
            continue
        ttft, tpot = e["ttft_ms"], e["tpot_ms"]
        replicas, wait_ms = 1, 0.0
        cost = e["cost_per_mtok"]
        if arrival_rps:
            mu = 1.0 / ((ttft + output_tokens * tpot) / 1e3)
            for r in range(1, 65):
                if arrival_rps / (r * batch * mu) >= 1.0:
                    continue
                wait_ms = _p95_wait_s(erlang, r * batch, mu, arrival_rps) * 1e3
                replicas = r
                if ttft + wait_ms <= sla_ttft_ms:
                    break
            else:
                wait_ms = math.inf
            cost = replicas * e["replica_price_hr"] / (arrival_rps * output_tokens * 3600) * 1e6
        p95_ttft = ttft + wait_ms
        meets = p95_ttft <= sla_ttft_ms
        out.append(Placement(
            accelerator=label, berth_key=hw, feasible=True, n_devices=e["n_devices"], replicas=replicas,
            ttft_ms=round(ttft, 1), tpot_ms=round(tpot, 2),
            p95_ttft_ms=round(p95_ttft, 1) if math.isfinite(p95_ttft) else None,
            p95_latency_ms=round(p95_ttft + output_tokens * tpot, 1) if math.isfinite(p95_ttft) else None,
            tokens_per_s_per_replica=round(e["tokens_per_s"], 1),
            fleet_price_hr=round(replicas * e["replica_price_hr"], 2),
            # a placement that misses the SLA has no cost per served token: it is undefined, not high
            cost_per_m_served_tokens_usd=round(cost, 4) if meets else None,
            bound=e["bound"], meets_sla=meets,
            reason="" if meets else f"p95 TTFT {p95_ttft:.0f} ms > SLA {sla_ttft_ms} ms",
        ))
    ok = [p for p in out if p.meets_sla and p.cost_per_m_served_tokens_usd is not None]
    for p in ok:
        p.on_pareto_frontier = not any(
            q is not p and q.cost_per_m_served_tokens_usd <= p.cost_per_m_served_tokens_usd
            and q.p95_latency_ms <= p.p95_latency_ms
            and (q.cost_per_m_served_tokens_usd < p.cost_per_m_served_tokens_usd
                 or q.p95_latency_ms < p.p95_latency_ms)
            for q in ok)
    best = min(ok, key=lambda p: p.cost_per_m_served_tokens_usd, default=None)
    return Frontier(model=model, berth_model=key, prompt_tokens=prompt_tokens, output_tokens=output_tokens,
                    sla_ttft_ms=sla_ttft_ms, batch=batch, arrival_rps=arrival_rps, engine=engine,
                    latency_basis=lat_basis, placements=out, recommended=best.accelerator if best else None,
                    note="" if ok else "no accelerator meets the SLA under these priors")
