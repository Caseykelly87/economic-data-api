"""Exact decimal arithmetic for the page summaries.

The serving marts compute every figure from exact decimals and round
once, half away from zero (Postgres ``round`` on numeric). The landing
fallback and the bundled files must give the same figures, including
when a value lands exactly on a half cent: an average of two stores'
sales does that about half the time. Float sums cannot decide those
ties reliably (the last bits depend on the order of the sum), so the
summaries work in ``Decimal`` and convert to float only at the end.

A float from the files or the landing tables becomes the decimal its
shortest representation spells (``repr``), which is the value the
simulator wrote: money has at most 2 decimals and rates 4, and the
ETL's build fails if a value has more.
"""
from __future__ import annotations

from collections.abc import Iterable
from decimal import ROUND_HALF_UP, Context, Decimal
from typing import Any

CENT = Decimal("0.01")
MICRO = Decimal("0.000001")
ZERO = Decimal(0)

# Enough digits that a quotient is exact well past the 6th decimal for
# any sum this data can reach; rounding then happens once, in quantize.
_DIVISION = Context(prec=50)


def dec(value: Any) -> Decimal:
    """``value`` as an exact decimal: Decimal and int as they are, a float
    (or numpy scalar) through its shortest representation."""
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int):
        return Decimal(value)
    if hasattr(value, "item"):
        return dec(value.item())
    return Decimal(repr(float(value)))


def total(values: Iterable[Any]) -> Decimal:
    """Exact sum."""
    return sum((dec(v) for v in values), ZERO)


def divide(part: Any, whole: Any) -> Decimal:
    return _DIVISION.divide(dec(part), dec(whole))


def money(value: Any) -> float:
    """Rounded to cents, half away from zero."""
    return float(dec(value).quantize(CENT, rounding=ROUND_HALF_UP))


def ratio(value: Any) -> float:
    """Rounded to 6 decimals, half away from zero."""
    return float(dec(value).quantize(MICRO, rounding=ROUND_HALF_UP))


def share(part: Any, whole: Any) -> float:
    """part / whole as a ratio; 0.0 when whole is 0 (a share of nothing)."""
    return 0.0 if dec(whole) == 0 else ratio(divide(part, whole))


def margin(weighted: Any, sales: Any) -> float | None:
    """Sales-weighted margin; None when there are no sales."""
    return None if dec(sales) == 0 else ratio(divide(weighted, sales))


def mean(values: Iterable[Any]) -> float | None:
    """Mean of the values that are present (None and NaN skipped), rounded
    to 6 decimals; None when none is present."""
    present = [dec(v) for v in values if v is not None and v == v]
    if not present:
        return None
    return ratio(divide(total(present), len(present)))
