from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import Annotated

from pydantic import PlainSerializer


def _serialize_money(value: Decimal) -> float:
    quantized = Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return float(quantized)


# Preserves exact Decimal arithmetic in Python/SQLAlchemy while serializing as JSON number
# so existing frontend components calling `.toFixed(2)` continue to work seamlessly.
Money = Annotated[
    Decimal,
    PlainSerializer(_serialize_money, return_type=float, when_used="json"),
]
