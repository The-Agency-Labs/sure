"""E*TRADE at Work "Holdings > Download > Download Expanded" (ByBenefitType_expanded)
-> ESPP purchases and dividend reinvestment lots, as buys on their real dates.

Built from the masked layout of the real file (2026-12-07). Two tables, as
sheets of an .xlsx or as one CSV with both header rows:

- ESPP: one "Purchase" row per purchase: Symbol, Purchase Date (30-Jan-2026),
  Purchase Price (what was paid), Purchased Qty., Tax Collection Shares, Net
  Shares, Purchase Date FMV, ... Each becomes a cash record (payroll money in,
  Net Shares x Purchase Price) and a buy of the net shares at the price paid;
  the purchase-date FMV goes with the trade for the "excluding the discount"
  view.
- OSPS: other stock plan shares, rows of Type "Dividend Reinvestment Shares":
  Date Acquired, Acquired Qty., Est. Cost Basis per share. Each is a buy paid
  from the account's cash (the dividend came in on the brokerage statement),
  so it has no cash record of its own.

Totals rows (no Symbol) are skipped. The file is a snapshot of the whole plan,
so its share total is the check: Sure must hold exactly that many on the day
the file was saved (``Parsed.holdings``, dated from the file name).

Shares withheld for tax, sales and other row types aren't handled yet and
send the file to review.
"""

from __future__ import annotations

import csv
import re
import zipfile
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from xml.etree import ElementTree as ET

from ..canonical import build_records
from . import Holding, ParseError, Parsed, TradeLine, account_ref_from

NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
      "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
      "p": "http://schemas.openxmlformats.org/package/2006/relationships"}
FILE_DATE = re.compile(r"__(\d{4}-\d{2}-\d{2})")


# -- reading -------------------------------------------------------------------

def _col(ref: str) -> int:
    n = 0
    for ch in re.match(r"[A-Z]+", ref).group():
        n = n * 26 + ord(ch) - 64
    return n - 1


def read_xlsx(path: Path) -> list[list[str]]:
    """All rows of all sheets, in order, as text (standard library only)."""
    try:
        z = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        raise ParseError("not a readable .xlsx file") from None
    with z:
        names = set(z.namelist())
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", NS):
                shared.append("".join(t.text or "" for t in si.iter(f"{{{NS['m']}}}t")))
        rels = {r.get("Id"): r.get("Target") for r in ET.fromstring(z.read("xl/_rels/workbook.xml.rels")).findall("p:Relationship", NS)}
        rows: list[list[str]] = []
        for sheet in ET.fromstring(z.read("xl/workbook.xml")).find("m:sheets", NS):
            target = rels[sheet.get(f"{{{NS['r']}}}id")].lstrip("/")
            target = target if target.startswith("xl/") else "xl/" + target
            for row in ET.fromstring(z.read(target)).iter(f"{{{NS['m']}}}row"):
                cells: dict[int, str] = {}
                for c in row.findall("m:c", NS):
                    kind, v = c.get("t"), c.find("m:v", NS)
                    if kind == "inlineStr":
                        text = "".join(t.text or "" for t in c.iter(f"{{{NS['m']}}}t"))
                    elif v is None:
                        text = ""
                    elif kind == "s":
                        text = shared[int(v.text)]
                    else:
                        text = v.text or ""
                    cells[_col(c.get("r"))] = text
                if cells:
                    rows.append([cells.get(i, "") for i in range(max(cells) + 1)])
        return rows


def read_rows(path: Path) -> list[list[str]]:
    if path.suffix.lower() == ".xlsx":
        return read_xlsx(path)
    with path.open(newline="", encoding="utf-8-sig") as f:
        return [row for row in csv.reader(f) if any(cell.strip() for cell in row)]


def tables(rows: list[list[str]]) -> dict[str, list[dict[str, str]]]:
    """Split rows into tables at each header row (first cell "Record Type");
    named by a column only that table has."""
    out: dict[str, list[dict[str, str]]] = {}
    header: list[str] | None = None
    name = ""
    for row in rows:
        cells = [c.strip() for c in row]
        if cells and cells[0] == "Record Type":
            header = cells
            name = "ESPP" if "Purchase Date" in header else "OSPS" if "Date Acquired" in header else "other"
            out.setdefault(name, [])
            continue
        if header is None:
            continue
        out[name].append(dict(zip(header, cells + [""] * (len(header) - len(cells)))))
    return out


# -- values ----------------------------------------------------------------------

def _num(text: str, what: str) -> Decimal:
    t = (text or "").replace("$", "").replace(",", "").replace("%", "").strip()
    try:
        return Decimal(t)
    except InvalidOperation:
        raise ParseError(f"{what} isn't a number") from None


def _date(text: str, what: str) -> str:
    t = (text or "").strip()
    for fmt in ("%d-%b-%Y", "%m/%d/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(t, fmt).date().isoformat()
        except ValueError:
            pass
    if re.fullmatch(r"\d+(\.0+)?", t):  # an Excel serial date
        return date.fromordinal(date(1899, 12, 30).toordinal() + int(float(t))).isoformat()
    raise ParseError(f"{what} isn't a date")


# -- parsing ---------------------------------------------------------------------

def parse_rows(rows: list[list[str]], *, account_ref: str, raw_file: str, as_of: str,
               currency: str = "USD", source: str = "etrade") -> Parsed:
    t = tables(rows)
    if "ESPP" not in t:
        raise ParseError("no ESPP table (a header row with 'Record Type' and 'Purchase Date')")
    if "other" in t:
        raise ParseError("a table this parser doesn't know")

    cash: list[tuple[str, Decimal, str]] = []
    buys: list[tuple[str, str, Decimal, Decimal, Decimal, Decimal | None, str, bool]] = []
    for r in t["ESPP"]:
        if not r.get("Symbol"):
            continue  # totals
        if r.get("Record Type") != "Purchase":
            raise ParseError("an ESPP row that isn't a purchase")
        fund = r["Symbol"].upper()
        d = _date(r["Purchase Date"], "a purchase date")
        price, bought = _num(r["Purchase Price"], "a purchase price"), _num(r["Purchased Qty."], "a purchased quantity")
        withheld, net = _num(r.get("Tax Collection Shares") or "0", "tax collection shares"), _num(r["Net Shares"], "net shares")
        if withheld != 0 or net != bought:
            raise ParseError("shares withheld for tax aren't handled yet")
        if price <= 0 or net <= 0:
            raise ParseError("a purchase has no price or quantity")
        fmv = _num(r["Purchase Date FMV"], "a purchase date FMV") if (r.get("Purchase Date FMV") or "").strip() else None
        paid = (net * price).quantize(Decimal("0.01"))
        cash.append((d, paid, f"ESPP purchase: {fund}"))
        buys.append((d, fund, net, price, paid, fmv, "ESPP purchase", True))

    for r in t.get("OSPS", []):
        if not r.get("Symbol"):
            continue
        if r.get("Type") != "Dividend Reinvestment Shares":
            raise ParseError("other stock plan shares of a type that isn't parsed yet")
        fund = r["Symbol"].upper()
        d = _date(r["Date Acquired"], "a date acquired")
        qty, cost = _num(r["Acquired Qty."], "an acquired quantity"), _num(r["Est. Cost Basis per share"], "a cost basis")
        if qty <= 0 or cost <= 0:
            raise ParseError("a reinvestment lot has no quantity or cost")
        buys.append((d, fund, qty, cost, (qty * cost).quantize(Decimal("0.01")), None, "Dividend reinvestment", False))

    if not buys:
        raise ParseError("no purchases found")
    records = build_records(cash, account_ref=account_ref, currency=currency, source=source, raw_file=raw_file)
    by_cash = iter(records)
    trades = []
    for n, (d, fund, qty, price, amount, fmv, activity, has_cash) in enumerate(buys):
        ext = f"{next(by_cash).external_id}:trade" if has_cash else f"{source}:{account_ref}:{d}:{fund}:drip:{n}:trade"
        trades.append(TradeLine(ext, account_ref, d, fund, qty, price, amount, currency, activity, fmv))

    holdings = []
    for fund in sorted({b[1] for b in buys}):
        mine = [b for b in buys if b[1] == fund]
        holdings.append(Holding(account_ref, as_of, fund, sum((b[2] for b in mine), Decimal(0)),
                                sum((b[4] for b in mine), Decimal(0)), min(b[0] for b in mine), currency))
    return Parsed(records=records, trades=trades, holdings=holdings)


def parse(path: Path, *, institution: str = "etrade", currency: str = "USD", **_) -> Parsed:
    m = FILE_DATE.search(path.name)
    if not m:
        raise ParseError(f"{path.name}: the file name must carry the date it was saved (<ref>__YYYY-MM-DD...)")
    return parse_rows(read_rows(path), account_ref=account_ref_from(path), raw_file=str(path),
                      as_of=m.group(1), currency=currency, source=institution)
