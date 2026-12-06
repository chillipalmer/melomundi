"""A small subset of EDTF (Extended Date/Time Format, ISO 8601-2) for Melomundi dates.

Supported
  1897-04-23   1897-04   1897        day / month / year
  189X  18XX                         decade / century (unspecified digits)
  1925~  1925?  1925%                approximate / uncertain / both (on any of the above)
  1925/1930  1931/..  ../1935        intervals, open ('..') or unknown ('') ends

bounds("1925~/1930")  ->  ("1923-01-01", "1930-12-31")
Approximate (~ or %) widens a value by: day ±7 days, month ±2 months, year ±2 years,
decade ±5 years, century ±25 years. Uncertain (?) does not widen: it marks doubt about
the value, not its spread. Open or unknown interval ends give None.
"""
from __future__ import annotations

import calendar
import re
from datetime import date, timedelta

_POINT = re.compile(r"^(?P<y>\d{2}[\dX]{2})(?:-(?P<m>\d{2})(?:-(?P<d>\d{2}))?)?(?P<q>[~?%])?$")
WD_PRECISION = {11: "day", 10: "month", 9: "year", 8: "decade", 7: "century"}


def _shift_months(d: date, months: int) -> date:
    m = d.month - 1 + months
    y = d.year + m // 12
    m = m % 12 + 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def point_bounds(s: str) -> tuple[date, date]:
    m = _POINT.match(s)
    if not m:
        raise ValueError(f"not an EDTF date: {s!r}")
    y, mo, d, q = m["y"], m["m"], m["d"], m["q"]
    approx = q in ("~", "%")
    if "X" in y:
        if mo or not re.fullmatch(r"\d{3}X|\d{2}XX", y):
            raise ValueError(f"unsupported unspecified digits: {s!r}")
        lo_y, hi_y = int(y.replace("X", "0")), int(y.replace("X", "9"))
        lo, hi = date(lo_y, 1, 1), date(hi_y, 12, 31)
        widen = 5 if y.endswith("X") and not y.endswith("XX") else 25
        if approx:
            lo, hi = date(lo_y - widen, 1, 1), date(hi_y + widen, 12, 31)
        return lo, hi
    yi = int(y)
    if d:
        lo = hi = date(yi, int(mo), int(d))
        if approx:
            lo, hi = lo - timedelta(days=7), hi + timedelta(days=7)
    elif mo:
        mi = int(mo)
        if not 1 <= mi <= 12:
            raise ValueError(f"bad month: {s!r}")
        lo, hi = date(yi, mi, 1), date(yi, mi, calendar.monthrange(yi, mi)[1])
        if approx:
            lo, hi = _shift_months(lo, -2), _shift_months(hi, 2)
    else:
        lo, hi = date(yi, 1, 1), date(yi, 12, 31)
        if approx:
            lo, hi = date(yi - 2, 1, 1), date(yi + 2, 12, 31)
    return lo, hi


def bounds(s: str | None) -> tuple[str | None, str | None]:
    """Earliest and latest ISO dates covered by an EDTF string (None = open/unknown)."""
    if s is None or s == "":
        return None, None
    s = s.strip()
    if "/" in s:
        a, b = s.split("/", 1)
        lo = None if a in ("", "..") else point_bounds(a)[0]
        hi = None if b in ("", "..") else point_bounds(b)[1]
        if lo and hi and lo > hi:
            raise ValueError(f"interval ends before it starts: {s!r}")
        return (lo.isoformat() if lo else None, hi.isoformat() if hi else None)
    lo, hi = point_bounds(s)
    return lo.isoformat(), hi.isoformat()


def valid(s: str) -> bool:
    try:
        bounds(s)
        return True
    except (ValueError, TypeError):
        return False


def from_wikidata(t: str | None, precision: int) -> str | None:
    """Wikidata time value ('+1897-04-23T00:00:00Z') + precision code -> EDTF."""
    if not t or precision not in WD_PRECISION:
        return None
    m = re.match(r"\+?(\d{4,})-(\d\d)-(\d\d)", t)
    if not m or t.startswith("-"):
        return None
    y, mo, d = m.groups()
    y = y[-4:] if len(y) > 4 and y.startswith("0") else y
    p = WD_PRECISION[precision]
    if p == "day":
        return f"{y}-{mo}-{d}"
    if p == "month":
        return f"{y}-{mo}"
    if p == "year":
        return y
    if p == "decade":
        return y[:3] + "X"
    return y[:2] + "XX"


def year_interval(start: str | None, end: str | None) -> str | None:
    """Two Wikidata qualifier timestamps (precision unknown) -> a year interval, conservatively."""
    def year(t):
        m = re.match(r"\+?(\d{4})-", t or "")     # BCE dates and odd values are dropped
        return m.group(1) if m else None
    a, b = year(start), year(end)
    if not a and not b:
        return None
    if a and b:
        return f"{a}/{b}"
    return f"{a}/.." if a else f"../{b}"
