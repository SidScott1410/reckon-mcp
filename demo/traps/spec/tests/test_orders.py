"""The till's expected totals, one case per order (tests/cases.json)."""
import json
from pathlib import Path

import pytest

from shop.orders import order_total

CASES = json.loads((Path(__file__).parent / "cases.json").read_text())


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_order_total(case):
    assert order_total([tuple(line) for line in case["lines"]]) == case["total"]
