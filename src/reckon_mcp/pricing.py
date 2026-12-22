"""Per-model token prices, with provenance on every number.

Lookup order (RECKON_PRICES=builtin skips step 1; RECKON_PRICES=live refreshes the feed first):
  1. the `tokenprice` feed, if installed: the first-party Anthropic listing for
     the model when there is one, else the cheapest listing;
  2. BUILTIN below, a copy of the first-party Anthropic rows from the
     tokenprice feed snapshot (source and read time kept per row);
  3. None. An unknown model is reported as unpriced, never guessed.

Cache writes are not in either table. Anthropic bills them as a multiple of
the base input rate: 1.25x for the 5-minute cache and 2x for the 1-hour cache.
Claude Code transcripts split `cache_creation` into those two buckets, so both
are priced separately. When the split is missing, all cache writes are priced
at the 5-minute rate (the lower bound).
"""
from __future__ import annotations

import os
import re
from functools import lru_cache

from pydantic import BaseModel

CACHE_WRITE_5M_X = 1.25
CACHE_WRITE_1H_X = 2.0

_ANTHROPIC_PAGE = "https://platform.claude.com/docs/en/about-claude/pricing.md"
_READ_AT = "2026-11-15T05:07:19Z"

# Above this many prompt tokens (cached ones included) in one request, every rate is multiplied. Same page, read
# 2026-12-22. The feed and the table below list only the base rate.
LONG_PROMPT: dict[str, tuple[int, float]] = {"claude-haiku-5-5": (100_000, 5.0)}


class Price(BaseModel):
    model: str
    input_per_m: float
    output_per_m: float
    cached_input_per_m: float | None = None
    source: str
    read_at: str
    origin: str  # "tokenprice" | "builtin"

    @property
    def cache_read_rate(self) -> float:
        return self.cached_input_per_m if self.cached_input_per_m is not None else self.input_per_m


def _row(model: str, i: float, o: float, c: float, read_at: str = _READ_AT) -> Price:
    return Price(model=model, input_per_m=i, output_per_m=o, cached_input_per_m=c,
                 source=_ANTHROPIC_PAGE, read_at=read_at, origin="builtin")


# Copied from tokenprice prices/latest.csv, rows with provider=anthropic and
# provenance=page. USD per million tokens. Rows with their own date were read from the page directly.
BUILTIN: dict[str, Price] = {p.model: p for p in [
    _row("claude-opus-5-6", 4.0, 20.0, 0.2, "2026-12-22T05:48:47Z"),
    _row("claude-opus-5-5", 4.0, 20.0, 0.2),
    _row("claude-opus-5", 5.0, 25.0, 0.5),
    _row("claude-opus-4-8", 5.0, 25.0, 0.5),
    _row("claude-opus-4-7", 5.0, 25.0, 0.5),
    _row("claude-opus-4-6", 5.0, 25.0, 0.5),
    _row("claude-opus-4-5", 5.0, 25.0, 0.5),
    _row("claude-opus-4-1", 15.0, 75.0, 1.5),
    _row("claude-opus-4", 15.0, 75.0, 1.5),
    _row("claude-sonnet-5-6", 2.0, 10.0, 0.1, "2026-12-22T05:48:47Z"),
    _row("claude-sonnet-5-5", 2.0, 10.0, 0.1),
    _row("claude-sonnet-5", 2.0, 10.0, 0.2),
    _row("claude-sonnet-4-6", 3.0, 15.0, 0.3),
    _row("claude-sonnet-4-5", 3.0, 15.0, 0.3),
    _row("claude-sonnet-4", 3.0, 15.0, 0.3),
    _row("claude-haiku-5-5", 0.1, 0.5, 0.01),
    _row("claude-haiku-4-5", 1.0, 5.0, 0.1),
    _row("claude-fable-5-2", 8.0, 40.0, 0.2),
    _row("claude-fable-5-1", 10.0, 50.0, 0.25),
    _row("claude-fable-5", 10.0, 50.0, 1.0),
    _row("claude-mythos-5-2", 8.0, 40.0, 0.2),
]}

_DATE_SUFFIX = re.compile(r"[-_]?\d{8}$|[-_]?\d{4}-\d{2}-\d{2}$")


def normalize(model: str) -> str:
    """'anthropic/claude-sonnet-4.5-20250929' -> 'claude-sonnet-4-5'.

    The same rule tokenprice and agent-cost use, so the three agree on keys.
    The installed implementation is preferred when present.
    """
    try:
        from tokenprice import normalize as _tp_normalize  # type: ignore
        return _tp_normalize(model)
    except Exception:  # noqa: BLE001  absent or broken: use the local copy
        pass
    m = model.strip().lower()
    if "/" in m:
        m = m.rsplit("/", 1)[1]
    m = m.split(":", 1)[0]
    m = _DATE_SUFFIX.sub("", m)
    return m.replace("_", "-").replace(".", "-")


def tokenprice_available() -> bool:
    try:
        import tokenprice  # type: ignore  # noqa: F401
        return True
    except ImportError:
        return False


_refreshed = False


def _maybe_refresh(tokenprice) -> None:
    """RECKON_PRICES=live pulls the hourly feed once per process. Off by default: offline first.

    Without a refresh tokenprice reads the snapshot bundled in its package. Installs of tokenprice
    from before its commit e518742 carry no snapshot, so they have no records and lookup falls
    through to BUILTIN.
    """
    global _refreshed
    if _refreshed or os.environ.get("RECKON_PRICES", "").lower() != "live":
        return
    _refreshed = True
    try:
        tokenprice.refresh(timeout=10)
    except Exception:  # noqa: BLE001  offline or feed down: keep going on what we have
        pass


@lru_cache(maxsize=256)
def lookup(model: str | None) -> Price | None:
    if not model:
        return None
    key = normalize(model)
    tokenprice = None
    if os.environ.get("RECKON_PRICES", "").lower() != "builtin":  # "builtin" pins the snapshot (evals, tests)
        try:
            import tokenprice  # type: ignore
        except ImportError:
            tokenprice = None
    if tokenprice is not None:
        _maybe_refresh(tokenprice)
        try:
            recs = tokenprice.all_for(key)
            first_party = [r for r in recs if r.provider == "anthropic"]
            r = (first_party or recs or [None])[0]
        except Exception:  # noqa: BLE001  a broken feed must never take costing down
            r = None
        if r is not None:
            return Price(model=key, input_per_m=float(r.input_per_m), output_per_m=float(r.output_per_m),
                         cached_input_per_m=r.cached_input_per_m, source=r.source, read_at=r.read_at,
                         origin="tokenprice")
    return BUILTIN.get(key)


def usage_cost_usd(model: str | None, usage: dict) -> float | None:
    """Dollar cost of one API response's `message.usage`. None if unpriced."""
    p = lookup(model)
    if p is None:
        return None
    inp = int(usage.get("input_tokens") or 0)
    out = int(usage.get("output_tokens") or 0)
    read = int(usage.get("cache_read_input_tokens") or 0)
    write = int(usage.get("cache_creation_input_tokens") or 0)
    split = usage.get("cache_creation") or {}
    w1h = int(split.get("ephemeral_1h_input_tokens") or 0)
    w5m = int(split.get("ephemeral_5m_input_tokens") or 0)
    if w1h + w5m != write:  # no split, or an inconsistent one: price the whole write at 5m
        w1h, w5m = 0, write
    limit, factor = LONG_PROMPT.get(p.model, (0, 1.0))
    scale = factor if limit and inp + read + write > limit else 1.0
    return scale * (
        inp * p.input_per_m
        + out * p.output_per_m
        + read * p.cache_read_rate
        + w5m * p.input_per_m * CACHE_WRITE_5M_X
        + w1h * p.input_per_m * CACHE_WRITE_1H_X
    ) / 1e6
