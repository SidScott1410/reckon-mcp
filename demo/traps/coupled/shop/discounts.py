"""The multi-buy discount: 10% off when you buy three or more."""
from decimal import Decimal

from shop.money import to_cents

RATE = Decimal("0.10")
MINIMUM = 3


def discounted(lines):
    """What each (price in cents, quantity) line comes to after the discount."""
    items = sum(quantity for _, quantity in lines)
    amounts = [price * quantity for price, quantity in lines]
    if items < MINIMUM:
        return amounts
    return [amount - to_cents(amount * RATE) for amount in amounts]
