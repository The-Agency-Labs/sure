"""E*TRADE at Work monthly client statement PDF -> share transfers + holdings.

Built from the masked layout of one real statement (2026-12, `ingest
pdf-structure`), so only the parts that statement had are handled:

- "For the Period November 1-30, 2026": the period (start and end dates).
- Holdings: ``<description> (<SYMBOL>) ... <qty> $<price> $<a> $<b> <gain>``.
  Which of a/b is total cost and which is market value is decided by the
  numbers (market value = qty x price), and cost + gain must equal market
  value, or the file goes to review.
- SECURITY TRANSFERS: ``<m>/<d> Transfer ... <qty> $<value>``: shares moved in
  from the stock plan. Each becomes a cash record (the shares' value on the
  day) and a buy, so Sure's cost basis is the value at transfer.

Anything else dated in the activity part (dividends, sales, outbound
transfers) raises ParseError, so the file goes to review instead of being
half-loaded. Add it here once a statement with that activity exists.
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from pathlib import Path

from ..canonical import build_records
from . import Holding, ParseError, Parsed, TradeLine, account_ref_from
from .sunlife import extract_text

MONTHS = {m: i for i, m in enumerate(
    "January February March April May June July August September October November December".split(), 1)}
PERIOD = re.compile(r"For the Period ([A-Z][a-z]+) (\d{1,2})\s*-\s*(?:([A-Z][a-z]+) )?(\d{1,2}), (\d{4})")
NUM = r"\(?\$?[\d,]+\.\d+\)?"
HOLDING = re.compile(
    rf"^(?P<desc>.+?)\s*\((?P<sym>[A-Z][A-Z.]{{0,6}})\)\s+(?:.*?\s)?(?P<qty>[\d,]+\.\d+)\s+\$(?P<price>[\d,]+\.\d+)"
    rf"\s+\$(?P<a>[\d,]+\.\d+)\s+\$(?P<b>[\d,]+\.\d+)\s+(?P<gain>{NUM})(?:\s|$)"
)
DATED = re.compile(r"^(\d{1,2})/(\d{1,2})\s+(\S.*)$")
TRANSFER = re.compile(rf"^(?P<what>.+?)\s+(?P<qty>[\d,]+\.\d+)\s+(?P<value>{NUM})\s*$")
SECTION = re.compile(r"^(SECURITY TRANSFERS|[A-Z][A-Z ,&/]{6,})$")


def _num(s: str) -> Decimal:
    neg = s.startswith("(") and s.endswith(")")
    v = Decimal(s.strip("()").replace("$", "").replace(",", ""))
    return -v if neg else v


def _period(text: str) -> tuple[str, str]:
    m = PERIOD.search(text)
    if not m:
        raise ParseError("no 'For the Period' line found")
    m1, d1, m2, d2, year = m.groups()
    try:
        start = date(int(year), MONTHS[m1], int(d1))
        end = date(int(year), MONTHS[m2 or m1], int(d2))
    except (KeyError, ValueError) as exc:
        raise ParseError(f"unreadable statement period: {exc}") from None
    return start.isoformat(), end.isoformat()


def parse_text(text: str, *, account_ref: str, raw_file: str, currency: str = "USD", source: str = "etrade") -> Parsed:
    start, end = _period(text)
    lines = [ln.strip() for ln in text.splitlines()]

    holdings: list[Holding] = []
    for ln in lines:
        m = HOLDING.match(ln)
        if not m:
            continue
        qty, price, a, b, gain = (_num(m.group(k)) for k in ("qty", "price", "a", "b", "gain"))
        value = qty * price
        mv, cost = (a, b) if abs(a - value) <= abs(b - value) else (b, a)
        if abs(mv - value) > max(Decimal("0.02"), mv * Decimal("0.005")) or abs(cost + gain - mv) > Decimal("0.02"):
            raise ParseError(f"holdings row for {m.group('sym')} doesn't add up (quantity x price, cost + gain)")
        holdings.append(Holding(account_ref, end, m.group("sym"), qty, cost, start, currency))
    if not holdings:
        raise ParseError("no holdings row found")
    symbols = {h.fund for h in holdings}
    if len(symbols) != len(holdings):
        raise ParseError("the same security appears twice in holdings")

    year = int(end[:4])
    section = ""
    rows: list[tuple[str, Decimal, str]] = []
    units: list[tuple[str, Decimal, Decimal]] = []
    for ln in lines:
        s = SECTION.match(ln)
        if s:
            section = s.group(1)
            continue
        m = DATED.match(ln)
        if not m:
            continue
        month, day, rest = int(m.group(1)), int(m.group(2)), m.group(3)
        if section != "SECURITY TRANSFERS":
            raise ParseError(f"activity in {section.title() or 'an unknown section'} isn't parsed yet")
        t = TRANSFER.match(rest)
        if not t or not t.group("what").lower().startswith("transfer"):
            raise ParseError("a security transfer line has an unexpected shape")
        if re.search(r"\bout\b|deliver", t.group("what"), re.I) or t.group("value").startswith("("):
            raise ParseError("outbound share transfers aren't handled yet")
        fund = next((sym for sym in symbols if re.search(rf"\b{re.escape(sym)}\b", t.group("what"))), None)
        if fund is None:
            if len(symbols) != 1:
                raise ParseError("can't tell which security a transfer is for")
            fund = next(iter(symbols))
        qty, value = _num(t.group("qty")), _num(t.group("value"))
        if qty <= 0 or value <= 0:
            raise ParseError("a security transfer has no quantity or value")
        try:
            d = date(year - (month > int(end[5:7])), month, day).isoformat()
        except ValueError:
            raise ParseError("a security transfer has an invalid date") from None
        rows.append((d, value, f"Shares transferred in: {fund}"))
        units.append((fund, qty, (value / qty).quantize(Decimal("0.0001"))))

    records = build_records(rows, account_ref=account_ref, currency=currency, source=source, raw_file=raw_file)
    trades = [
        TradeLine(f"{r.external_id}:trade", account_ref, r.date, fund, qty, price, r.amount, currency, "Transfer in")
        for r, (fund, qty, price) in zip(records, units)
    ]
    return Parsed(records=records, trades=trades, holdings=holdings)


def parse(path: Path, *, institution: str = "etrade", currency: str = "USD", **_) -> Parsed:
    return parse_text(extract_text(path), account_ref=account_ref_from(path), raw_file=str(path),
                      currency=currency, source=institution)
