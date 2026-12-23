"""Receipt lines."""
from till.pricing import bulk_price, with_tax


def line(name, unit, quantity):
    return f"{name} x{quantity}: {bulk_price(unit, quantity) / 100:.2f}"


def total(items):
    return with_tax(sum(bulk_price(unit, quantity) for _, unit, quantity in items))
