"""E*TRADE at Work monthly client statement PDF -> transactions, trades, holdings.

Built from the masked layout of the real statements (2026-02..11, `ingest
pdf-structure`); only what they contained is handled:

- "For the Period November 1-30, 2026": the period (start and end dates).
- Holdings: ``<description> (<SYMBOL>) <qty> $<price> $<a> $<b> <gain>``. Which
  of a/b is total cost and which is market value is decided by the numbers
  (market value = qty x price), and cost + gain must equal market value.
- SECURITY TRANSFERS: ``<m>/<d> Transfer into Account <security> <qty> $<value>``:
  ESPP shares arriving from the stock plan (a few days after the purchase).
  Cash record (value on the day) + buy, so cost basis is the value at transfer.
- CASH FLOW ACTIVITY BY DATE: Qualified Dividend (cash in), Tax Withholding
  (cash out) and Dividend Reinvestment (cash out). The reinvested shares are
  bought in the stock plan, not this account: they never appear in its
  holdings (checked against all 2026 statements; each month's count matches
  without them), so they are not a buy here. Rows can wrap onto the next
  lines; they are joined until the amount.
- The bank deposit sweep section is skipped: swept cash is still cash.

Any other dated activity raises ParseError, so the file goes to review instead
of being half-loaded.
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
NUM = r"\$?\(?\$?[\d,]+\.\d+\)?"
HOLDING = re.compile(
    rf"^(?P<desc>.+?)\s*\((?P<sym>[A-Z][A-Z.]{{0,6}})\)\s+(?:.*?\s)?(?P<qty>[\d,]+\.\d+)\s+\$(?P<price>[\d,]+\.\d+)"
    rf"\s+\$(?P<a>[\d,]+\.\d+)\s+\$(?P<b>[\d,]+\.\d+)\s+(?P<gain>{NUM})(?:\s|$)"
)
DATED = re.compile(r"^(\d{1,2})/(\d{1,2})\s+(\S.*)$")
TRANSFER = re.compile(rf"^(?P<what>.+?)\s+(?P<qty>[\d,]+\.\d+)\s+(?P<value>{NUM})\s*$")
SECTION = re.compile(r"^(SECURITY TRANSFERS|CASH FLOW ACTIVITY BY DATE|[A-Z][A-Z ,&/()]{6,}ACTIVITY|MESSAGES)$")
AMOUNT_END = re.compile(rf"(?P<amt>{NUM})\s*$")
REINVEST = re.compile(rf"(?P<qty>[\d,]+\.\d+)\s+\$?(?P<price>[\d,]+\.\d+)\s+(?P<amt>{NUM})\s*$")


def _num(s: str) -> Decimal:
    s = s.replace("$", "")
    neg = s.startswith("(") and s.endswith(")")
    v = Decimal(s.strip("()").replace(",", ""))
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


def parse_text(text: str, *, account_ref: str, raw_file: str, currency: str = "USD", source: str = "etrade",
               cash_only: bool = False) -> Parsed:
    """``cash_only``: the shares come from the benefits download (etrade_benefits),
    so only dividends and tax withheld are taken from the statement; transfers,
    reinvestments and the holdings check belong to that file."""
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

    def when(month: int, day: int) -> str:
        try:
            return date(year - (month > int(end[5:7])), month, day).isoformat()
        except ValueError:
            raise ParseError("an activity line has an invalid date") from None

    def fund_of(text: str) -> str:
        found = next((sym for sym in symbols if re.search(rf"\b{re.escape(sym)}\b", text)), None)
        if found is None:
            if len(symbols) != 1:
                raise ParseError("can't tell which security an activity line is for")
            found = next(iter(symbols))
        return found

    # (date, cash amount or None, description, trade (fund, qty, price, cost) or None)
    events: list[tuple[str, Decimal | None, str, tuple | None]] = []
    section = ""
    i = 0
    while i < len(lines):
        ln = lines[i]
        i += 1
        s = SECTION.match(ln)
        if s:
            section = s.group(1)
            continue
        m = DATED.match(ln)
        if not m:
            continue
        d, rest = when(int(m.group(1)), int(m.group(2))), m.group(3)
        rest = re.sub(r"^\d{1,2}/\d{1,2}\s+", "", rest)  # a settlement date, if printed
        if "BANK DEPOSIT PROGRAM" in section:
            continue
        if section == "SECURITY TRANSFERS":
            t = TRANSFER.match(rest)
            if not t or not t.group("what").lower().startswith("transfer"):
                raise ParseError("a security transfer line has an unexpected shape")
            if re.search(r"\bout\b|deliver", t.group("what"), re.I) or "(" in t.group("value"):
                raise ParseError("outbound share transfers aren't handled yet")
            fund, qty, value = fund_of(t.group("what")), _num(t.group("qty")), _num(t.group("value"))
            if qty <= 0 or value <= 0:
                raise ParseError("a security transfer has no quantity or value")
            events.append((d, value, f"Shares transferred in: {fund}", (fund, qty, (value / qty).quantize(Decimal("0.0001")), value)))
            continue
        if section != "CASH FLOW ACTIVITY BY DATE":
            raise ParseError(f"activity in {section.title() or 'an unknown section'} isn't parsed yet")
        while not AMOUNT_END.search(rest) and i < len(lines) and not DATED.match(lines[i]) and not lines[i].startswith("NET "):
            rest += " " + lines[i]
            i += 1
        a = AMOUNT_END.search(rest)
        if not a:
            raise ParseError("a cash flow line has no amount")
        amount = _num(a.group("amt"))
        kind = rest.lower()
        if kind.startswith("dividend reinvestment"):
            r = REINVEST.search(rest)
            if not r or amount >= 0:
                raise ParseError("a dividend reinvestment line has an unexpected shape")
            fund, qty, price = fund_of(rest), _num(r.group("qty")), _num(r.group("price"))
            if abs(qty * price + amount) > Decimal("0.02"):
                raise ParseError("a dividend reinvestment doesn't add up (quantity x price)")
            events.append((d, amount, f"Dividend reinvested in the stock plan: {fund}", None))
        elif re.match(r"(qualified |non-?qualified |ordinary )?dividend\b", kind):
            if amount <= 0:
                raise ParseError("a dividend line isn't a credit")
            events.append((d, amount, f"Dividend: {fund_of(rest)}", None))
        elif kind.startswith("tax withholding"):
            if amount >= 0:
                raise ParseError("a tax withholding line isn't a debit")
            events.append((d, amount, f"Tax withheld: {fund_of(rest)} dividend", None))
        else:
            raise ParseError("a cash flow activity type isn't parsed yet")

    if cash_only:
        events = [e for e in events if e[3] is None and not e[2].startswith("Dividend reinvested")]
        holdings = []
    cash = [(d, amt, desc) for d, amt, desc, _ in events if amt is not None]
    records = build_records(cash, account_ref=account_ref, currency=currency, source=source, raw_file=raw_file)
    by_event = iter(records)
    trades = []
    for n, (d, amt, desc, trade) in enumerate(events):
        rec = next(by_event) if amt is not None else None
        if trade is None:
            continue
        fund, qty, price, cost = trade
        ext = f"{rec.external_id}:trade" if rec else f"{source}:{account_ref}:{d}:{desc}:{n}:trade"
        trades.append(TradeLine(ext, account_ref, d, fund, qty, price, cost, currency, "Transfer in"))
    return Parsed(records=records, trades=trades, holdings=holdings)


def parse(path: Path, *, institution: str = "etrade", currency: str = "USD", statements: str = "full", **_) -> Parsed:
    if statements not in ("full", "cash_only"):
        raise ParseError(f"formats.etrade.statements must be 'full' or 'cash_only', not {statements!r}")
    return parse_text(extract_text(path), account_ref=account_ref_from(path), raw_file=str(path),
                      currency=currency, source=institution, cash_only=statements == "cash_only")
