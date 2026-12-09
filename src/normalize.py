"""Parsing/normalization helpers for dirty exported data and free-text emails."""
from __future__ import annotations

import re
from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional

_ORDER_RE = re.compile(r"(?<!\d)(?:LF[\s\-]*|#\s*)?(\d{6})(?!\d)", re.IGNORECASE)
_MONEY_RE = re.compile(r"-?\d+(?:\.\d+)?")


def normalize_email(value: Optional[str]) -> str:
    return (value or "").strip().lower()


def find_order_id(text: str) -> Optional[str]:
    """Extract an order reference written in any of the observed formats."""
    if not text:
        return None
    for match in _ORDER_RE.finditer(text):
        digits = match.group(1)
        if 100000 <= int(digits) <= 999999:
            return f"LF-{digits}"
    return None


def normalize_order_id(text: str) -> Optional[str]:
    return find_order_id(text)


def parse_money_to_cents(value) -> int:
    """'$129.00' / 'USD 24.00' / '223.00' -> integer cents."""
    if value is None:
        return 0
    if isinstance(value, (int, Decimal)):
        return int(Decimal(str(value)).scaleb(2).to_integral_value(ROUND_HALF_UP))
    text = str(value)
    match = _MONEY_RE.search(text.replace(",", ""))
    if not match:
        return 0
    amount = Decimal(match.group(0))
    return int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def cents_to_usd(cents: int) -> float:
    return float(Decimal(cents) / Decimal(100))


def parse_ts(value: Optional[str]) -> Optional[datetime]:
    """Parse ISO timestamps (with or without tz) into naive UTC datetimes."""
    if not value:
        return None
    text = str(value).strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def parse_order_date(value: Optional[str]) -> Optional[date]:
    """Order dates come as ISO (YYYY-MM-DD) or day-first DD/MM/YYYY."""
    if not value:
        return None
    text = str(value).strip()
    try:
        return datetime.fromisoformat(text).date()
    except ValueError:
        pass
    match = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", text)
    if match:
        day, month, year = (int(x) for x in match.groups())
        try:
            return date(year, month, day)
        except ValueError:
            return None
    return None


def days_between(earlier: Optional[datetime], later: Optional[datetime]) -> Optional[int]:
    if earlier is None or later is None:
        return None
    return (later - earlier).days


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
