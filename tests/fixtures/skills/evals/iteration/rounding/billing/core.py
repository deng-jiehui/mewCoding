"""共用数值逻辑。"""

from decimal import Decimal, ROUND_HALF_EVEN, ROUND_HALF_UP

MODES = {"even": ROUND_HALF_EVEN, "up": ROUND_HALF_UP}


def integer(amount):
    return str(Decimal(amount).quantize(Decimal("1")))
