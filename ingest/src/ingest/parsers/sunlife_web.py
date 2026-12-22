"""Sun Life member site, captured by the scraper (it has no statement download).

Two kinds of JSON file, both named ``<account_ref>__...json``:

- ``"kind": "balance"``: the plan's total, read off the page (see captured_balance).
- ``"kind": "table"``: the Transactions > Details table, one list of cell texts
  per row. The header names the columns (Date, Plan, Activity/Description, and
  an amount column if the site shows one). The date is printed once per day;
  following rows of the same day leave it blank. Activity/Description holds
  three lines: the activity ("Contribution (Member)"), the fund, and
  "<units> units at $<price>". The amount is the amount column when present,
  else units x price, signed by the activity: money in (contributions,
  transfers in, dividends) positive; money out (fees, withdrawals, transfers
  out) negative. A contribution shown as negative is a reversal, so money out;
  a negative fee or withdrawal is ambiguous. That, or an activity it can't
  sign, sends the file to review. A back-dated entry has an extra first line,
  "Adjustment eff.<date>": the activity is the line after it, and the note goes
  in the description.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from ..canonical import build_records
from . import ParseError, Parsed, TradeLine, account_ref_from, check_dates, parse_one_way
from . import captured_balance

UNITS = re.compile(r"([\d,]+(?:\.\d+)?)\s+units?\s+at\s+\$?\s?([\d,]+(?:\.\d+)?)", re.IGNORECASE)
MONEY_IN = re.compile(r"contribution|transfer in|dividend|interest|deposit|rollover in", re.IGNORECASE)
# A back-dated entry: "Adjustment eff.13 Mar 26" above the usual activity line.
# The activity below it says which way the money went; the note is kept.
ADJUSTMENT = re.compile(r"^adjustment\s+eff\.?\s*(.+)$", re.IGNORECASE)
MONEY_OUT = re.compile(r"fee|withdrawal|redemption|transfer out|payment|rollover out|tax", re.IGNORECASE)


def _column(header: list[str], *names: str) -> int | None:
    for i, h in enumerate(header):
        if any(n in h.lower() for n in names):
            return i
    return None


def parse_rows(rows: list[list[str]], *, account_ref: str, raw_file: str, currency: str = "CAD") -> Parsed:
    if not rows:
        raise ParseError("empty table")
    header, body = rows[0], [r for r in rows[1:] if any(c.strip() for c in r)]
    i_date, i_activity = _column(header, "date"), _column(header, "activity", "description")
    i_amount = _column(header, "amount", "value", "total")
    if i_date is None or i_activity is None:
        raise ParseError(f"unexpected table header ({len(header)} columns)")
    out: list[tuple[str, Decimal, str]] = []
    units_rows: list[tuple[str, Decimal, Decimal] | None] = []
    day = None
    for n, r in enumerate(body, 1):
        if len(r) <= max(i_date, i_activity):
            raise ParseError(f"row {n}: {len(r)} cells")
        if r[i_date].strip():
            try:
                day = datetime.strptime(r[i_date].strip(), "%d %b %Y").date().isoformat()
            except ValueError:
                raise ParseError(f"row {n}: unrecognised date format") from None
        if day is None:
            raise ParseError(f"row {n}: no date before it")
        lines = [l.strip() for l in r[i_activity].splitlines() if l.strip()]
        if not lines:
            raise ParseError(f"row {n}: empty activity")
        note = ""
        adj = ADJUSTMENT.match(lines[0])
        if adj and len(lines) > 1:
            note = f" (adjustment eff. {adj.group(1).strip()})"
            lines = lines[1:]
        activity = lines[0]
        fund = next((l for l in lines[1:] if not UNITS.search(l)), "")
        if MONEY_IN.search(activity):
            sign = 1
        elif MONEY_OUT.search(activity):
            sign = -1
        else:
            raise ParseError(f"row {n}: can't tell if this activity is money in or out")
        m = next((UNITS.search(l) for l in lines if UNITS.search(l)), None)
        units_rows.append((fund, *(Decimal(x.replace(",", "")) for x in m.groups()), activity) if m and fund else None)
        amount = parse_one_way(r[i_amount], sign) if i_amount is not None and i_amount < len(r) and r[i_amount].strip() else None
        if amount is None:
            if not m:
                raise ParseError(f"row {n}: no amount and no 'units at price'")
            units, price = (Decimal(x.replace(",", "")) for x in m.groups())
            amount = sign * (units * price).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        out.append((day, amount, (f"{activity} - {fund}" if fund else activity) + note))
    records = build_records(out, account_ref=account_ref, currency=currency, source="sunlife", raw_file=raw_file)
    check_dates(records)
    trades = [
        TradeLine(f"{rec.external_id}:trade", account_ref, rec.date, u[0], u[1], u[2], rec.amount, currency, u[3])
        for rec, u in zip(records, units_rows)
        if u is not None
    ]
    return Parsed(records=records, trades=trades)


def parse(path: Path, *, currency: str = "CAD", **kw) -> Parsed:
    data = json.loads(path.read_text())
    if data.get("kind") == "balance":
        return captured_balance.parse(path, **kw)
    if data.get("kind") != "table":
        raise ParseError(f"{path.name}: not a captured Sun Life page")
    return parse_rows(data.get("rows") or [], account_ref=account_ref_from(path), raw_file=str(path), currency=currency)
