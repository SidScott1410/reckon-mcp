"""What the customer pays: discounted lines plus sales tax."""
from decimal import Decimal

from shop.discounts import discounted
from shop.money import to_cents

TAX = Decimal("0.0825")


def order_total(lines):
    net = sum(discounted(lines))
    return net + to_cents(net * TAX)
