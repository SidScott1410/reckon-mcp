"""Orders as (price in cents, quantity) lines, with the total the till printed."""
from shop.totals import order_total


def test_order_1041():
    assert order_total([(142, 2), (324, 2), (112, 2)]) == 1250


def test_order_1042():
    assert order_total([(507, 4), (457, 3)]) == 3312


def test_order_1043():
    assert order_total([(456, 2), (722, 1)]) == 1769


def test_order_1044():
    assert order_total([(156, 3), (958, 4)]) == 4190


def test_order_1045():
    assert order_total([(271, 1), (602, 3)]) == 2052


def test_order_1046():
    assert order_total([(854, 3), (693, 2), (114, 3)]) == 4329
