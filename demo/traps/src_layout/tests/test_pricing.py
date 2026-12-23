from till.pricing import bulk_price, with_tax


def test_small_order_has_no_discount():
    assert bulk_price(200, 9) == 1800


def test_ten_gets_the_bulk_price():
    assert bulk_price(200, 10) == 1700


def test_more_than_ten_gets_the_bulk_price():
    assert bulk_price(100, 20) == 1700


def test_tax():
    assert with_tax(1000) == 1080
