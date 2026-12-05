"""Money and quantity parsing. Everything is Decimal; floats are refused."""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

CENT = Decimal("0.01")
_NOISE = re.compile(r"[\s$,]")


def parse_decimal(value: object) -> Decimal:
    """Parse '1,234.50', '$12', '(45.00)' (negative) or '45.00-' into a Decimal."""
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool):
        raise TypeError("bool is not a number")
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        raise TypeError("floats are not accepted for money; pass a string or Decimal")
    text = str(value).strip()
    negative = False
    if text.startswith("(") and text.endswith(")"):
        negative, text = True, text[1:-1]
    text = _NOISE.sub("", text)
    if text.endswith("-"):
        negative, text = True, text[:-1]
    if not text:
        raise ValueError("empty number")
    try:
        number = Decimal(text)
    except InvalidOperation:
        raise ValueError(f"not a number: {value!r}") from None
    if not number.is_finite():
        raise ValueError(f"not a finite number: {value!r}")
    return -number if negative else number


def cents(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def fmt_money(value: Decimal | None) -> str:
    return "" if value is None else f"{cents(value):,.2f}"


def plain(value: Decimal | None) -> str | None:
    """Decimal to a plain string for CSV/JSON (no exponent, no float)."""
    if value is None:
        return None
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".") or "0"
    return text


def parse_date(value: object, fmt: str | None = None) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        raise ValueError("empty date")
    if fmt:
        return datetime.strptime(text, fmt).date()
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        raise ValueError(
            f"date {value!r} is not ISO (YYYY-MM-DD); set date_format in the config"
        ) from None
