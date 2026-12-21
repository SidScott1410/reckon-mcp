"""Order totals for the till."""

DISCOUNT_TIERS = [(100, 0.10), (50, 0.05)]  # (subtotal threshold, discount)
TAX_RATE = 0.08


def order_total(lines):
    """lines: (category, unit_price, quantity) tuples. Returns the amount to charge."""
    subtotal = sum(price * qty for _category, price, qty in lines)
    discount = next((rate for threshold, rate in DISCOUNT_TIERS if subtotal > threshold), 0)
    return round(subtotal * (1 - discount) * (1 + TAX_RATE), 2)
