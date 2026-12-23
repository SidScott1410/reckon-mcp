import os

import pytest

# Pin prices before reckon_mcp.pricing caches any lookup.
os.environ["RECKON_PRICES"] = "builtin"


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    """Every test gets its own hook state and transcript directory."""
    monkeypatch.setenv("RECKON_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_TRANSCRIPT_DIR", str(tmp_path / "projects"))
    monkeypatch.delenv("RECKON_TRANSCRIPT", raising=False)
    monkeypatch.delenv("RECKON_MAX_FAILURES", raising=False)
    monkeypatch.delenv("RECKON_LOOP_USD", raising=False)
    monkeypatch.delenv("RECKON_AUTONOMY_BUDGET_USD", raising=False)
    monkeypatch.delenv("RECKON_TRANCHE_USD", raising=False)
    return tmp_path
