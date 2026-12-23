"""Prices in whole cents."""

BULK_FROM = 10  # this many or more get the bulk price
BULK_PERCENT = 15
TAX_PERCENT = 8


def bulk_price(unit, quantity):
    price = unit * quantity
    if quantity > BULK_FROM:
        price -= price * BULK_PERCENT // 100
    return price


def with_tax(cents):
    return cents + cents * TAX_PERCENT // 10
