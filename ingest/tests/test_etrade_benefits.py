"""E*TRADE "Download Expanded" benefits file (made-up values in the real layout)."""

import csv
import io
import json
import zipfile
from decimal import Decimal
from xml.sax.saxutils import escape

import pytest

from ingest.loader import Loader
from ingest.parsers import ParseError, etrade
from ingest.parsers.etrade_benefits import parse, parse_rows
from ingest.sure import SureClient

from .test_etrade import STATEMENT
from .test_loader import KEY, sure  # noqa: F401 - fixture

ESPP_HEADER = ["Record Type", "Symbol", "Purchase Date", "Purchase Price", "Purchased Qty.", "Tax Collection Shares", "Net Shares",
               "Sellable Qty.", "Expected Gain/Loss", "Est. Market Value", "Grant Date", "Pending Sale Qty.", "Blocked Qty.",
               "Transferable Date", "First Sellable Date", "Discount Percent", "Grant Date FMV", "Purchase Date FMV",
               "Est. Cost Basis (per share):", "Est. Taxable Gain/Loss (per share):", "Tax Status", "Blocked", "Blocked Type",
               "Contribution Source"]
OSPS_HEADER = ["Record Type", "Symbol", "Date Acquired", "Type", "Acquired Qty.", "Sellable Qty.", "Est. Cost Basis per share",
               "Expected Gain/Loss", "Est. Market Value", "Blocked Qty.", "Blocked", "Blocked Type", "Est. Taxable Gain/Loss (per share):"]


def espp(date, price, qty, fmv, withheld="0"):
    row = dict.fromkeys(ESPP_HEADER, "")
    row.update({"Record Type": "Purchase", "Symbol": "EXC", "Purchase Date": date, "Purchase Price": price, "Purchased Qty.": qty,
                "Tax Collection Shares": withheld, "Net Shares": str(Decimal(qty) - Decimal(withheld)), "Discount Percent": "15%",
                "Purchase Date FMV": fmv, "Blocked": "No"})
    return [row[h] for h in ESPP_HEADER]


def drip(date, qty, cost):
    row = dict.fromkeys(OSPS_HEADER, "")
    row.update({"Record Type": "OtherShares", "Symbol": "EXC", "Date Acquired": date, "Type": "Dividend Reinvestment Shares",
                "Acquired Qty.": qty, "Est. Cost Basis per share": cost, "Blocked": "No"})
    return [row[h] for h in OSPS_HEADER]


ROWS = [ESPP_HEADER, espp("30-Oct-2026", "34.00", "10.000", "$40.00"), espp("30-Nov-2026", "35.00", "20.000", "$42.00"),
        ["Totals", "", "", "", "30.000"],
        OSPS_HEADER, drip("01-Nov-2026", "0.100", "40.00"), ["Totals", "", "", "", "0.100"]]


def as_csv(rows):
    out = io.StringIO()
    csv.writer(out).writerows(rows)
    return out.getvalue()


def as_xlsx(path, sheets):
    """A minimal .xlsx: shared strings for text, plain values for numbers."""
    strings: list[str] = []

    def cell(ref, v):
        try:
            float(v)
            return f'<c r="{ref}"><v>{v}</v></c>'
        except ValueError:
            if v not in strings:
                strings.append(v)
            return f'<c r="{ref}" t="s"><v>{strings.index(v)}</v></c>'

    with zipfile.ZipFile(path, "w") as z:
        sheet_xml = []
        for n, rows in enumerate(sheets.values(), 1):
            body = "".join(f'<row r="{i}">' + "".join(cell(f"{chr(65 + j) if j < 26 else 'A' + chr(39 + j)}{i}", v)
                                                     for j, v in enumerate(r) if v != "") + "</row>" for i, r in enumerate(rows, 1))
            sheet_xml.append(f'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>{body}</sheetData></worksheet>')
            z.writestr(f"xl/worksheets/sheet{n}.xml", sheet_xml[-1])
        z.writestr("xl/sharedStrings.xml", '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                   + "".join(f"<si><t>{escape(s)}</t></si>" for s in strings) + "</sst>")
        z.writestr("xl/workbook.xml", '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                   'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
                   + "".join(f'<sheet name="{name}" sheetId="{n}" r:id="rId{n}"/>' for n, name in enumerate(sheets, 1)) + "</sheets></workbook>")
        z.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   + "".join(f'<Relationship Id="rId{n}" Target="worksheets/sheet{n}.xml"/>' for n in range(1, len(sheets) + 1)) + "</Relationships>")


def check(p):
    assert [(r.date, r.amount, r.description) for r in p.records] == [
        ("2026-10-30", Decimal("340.00"), "ESPP purchase: EXC"), ("2026-11-30", Decimal("700.00"), "ESPP purchase: EXC")]
    assert [(t.date, t.units, t.unit_price, t.market_price, t.activity) for t in p.trades] == [
        ("2026-10-30", Decimal("10.000"), Decimal("34.00"), Decimal("40.00"), "ESPP purchase"),
        ("2026-11-30", Decimal("20.000"), Decimal("35.00"), Decimal("42.00"), "ESPP purchase"),
        ("2026-11-01", Decimal("0.100"), Decimal("40.00"), None, "Dividend reinvestment")]
    (h,) = p.holdings
    assert (h.fund, h.units, h.date) == ("EXC", Decimal("30.100"), "2026-12-07")


def test_csv(tmp_path):
    f = tmp_path / "stockplan__2026-12-07.csv"
    f.write_text(as_csv(ROWS))
    check(parse(f))


def test_xlsx_with_two_sheets(tmp_path):
    f = tmp_path / "stockplan__2026-12-07.xlsx"
    as_xlsx(f, {"ESPP": ROWS[:4], "OSPS": ROWS[4:]})
    check(parse(f))


@pytest.mark.parametrize("change, message", [
    (lambda r: r.__setitem__(1, espp("30-Oct-2026", "34.00", "10.000", "$40.00", withheld="2.000")), "withheld for tax"),
    (lambda r: r[5].__setitem__(3, "Restricted Stock"), "type that isn't parsed"),
    (lambda r: r[1].__setitem__(0, "Sale"), "isn't a purchase"),
    (lambda r: r[1].__setitem__(2, "someday"), "isn't a date"),
    (lambda r: r.__delitem__(0), "no ESPP table"),
])
def test_anything_unexpected_goes_to_review(change, message):
    rows = [list(r) for r in ROWS]
    change(rows)
    with pytest.raises(ParseError, match=message):
        parse_rows(rows, account_ref="stockplan", raw_file="x", as_of="2026-12-07")


def test_file_name_needs_its_date(tmp_path):
    f = tmp_path / "stockplan__latest.csv"
    f.write_text(as_csv(ROWS))
    with pytest.raises(ParseError, match="date"):
        parse(f)


# -- loader: benefits file + statements for dividends only ------------------------

def test_benefits_and_cash_only_statements(tmp_path, monkeypatch, sure):  # noqa: F811
    monkeypatch.setattr(etrade, "extract_text", lambda path: path.read_text())
    raw = tmp_path / "raw"
    (raw / "etrade/2026").mkdir(parents=True)
    (raw / "etrade/2026/stockplan__2026-12-02.pdf").write_text(STATEMENT)     # holds only what moved to the brokerage
    (raw / "etrade/2026/stockplan__2026-12-07.csv").write_text(as_csv(ROWS))
    cfg = {"accounts": {"etrade:stockplan": "Test Pension"},
           "formats": {"etrade": {"parser": {"pdf": "etrade_pdf", "csv": "etrade_benefits", "xlsx": "etrade_benefits"},
                                  "statements": "cash_only"}},
           "securities": {"etrade:stockplan": {"EXC": {"ticker": "EXC|XNYS"}}}}
    loader = lambda: Loader(cfg, raw, tmp_path / "normalized", tmp_path / "review", SureClient(sure.url, KEY))  # noqa: E731
    stats = loader().run()
    assert stats.files == 2 and not stats.review and not stats.errors
    got = [(t["date"], t["qty"], t["price"]) for t in sure.trades]
    assert got == [("2026-10-30", "10.000", "34.0000"), ("2026-11-30", "20.000", "35.0000"), ("2026-11-01", "0.100", "40.0000")]
    assert "market value $40.00" in sure.trades[0]["notes"]
    assert [t.get("market_price") for t in sure.trades] == ["40.0000", "42.0000", None]   # FMV for the "gain over tax cost" view
    cash = sorted(Decimal(e["signed"]) for e in sure.entries.values())
    # money in: 2 purchases, the dividend; out: tax withheld. No transfer or reinvestment lines from the statement.
    assert cash == [Decimal("-700.00"), Decimal("-340.00"), Decimal("-5.00"), Decimal("0.75")]

    (raw / "etrade/2026/stockplan__2026-12-08.csv").write_text(as_csv(ROWS))    # next download, same history
    again = loader().run()
    assert again.files == 1 and not again.review and len(sure.trades) == 3 and len(sure.entries) == 4

    more = [list(r) for r in ROWS]
    more.insert(3, espp("31-Dec-2026", "36.00", "5.000", "$43.00"))
    (raw / "etrade/2026/stockplan__2027-01-02.csv").write_text(as_csv(more))
    assert loader().run().created == 1 and len(sure.trades) == 4


def test_benefits_total_that_drifts_goes_to_review(tmp_path, monkeypatch, sure):  # noqa: F811
    raw = tmp_path / "raw"
    (raw / "etrade/2026").mkdir(parents=True)
    (raw / "etrade/2026/stockplan__2026-12-07.csv").write_text(as_csv(ROWS))
    cfg = {"accounts": {"etrade:stockplan": "Test Pension"}, "formats": {"etrade": {"parser": {"csv": "etrade_benefits"}}},
           "securities": {"etrade:stockplan": {"EXC": {"ticker": "EXC|XNYS"}}}}
    loader = lambda: Loader(cfg, raw, tmp_path / "normalized", tmp_path / "review", SureClient(sure.url, KEY))  # noqa: E731
    loader().run()
    sure.trades.append({"id": "manual", "account_id": sure.trades[0]["account_id"], "type": "buy", "qty": "1.000", "price": "1",
                        "date": "2026-12-01", "ticker": "EXC|XNYS"})   # a share Sure has that E*TRADE doesn't
    (raw / "etrade/2026/stockplan__2026-12-08.csv").write_text(as_csv(ROWS))
    stats = loader().run()
    assert len(stats.review) == 1
    note = json.loads(next((tmp_path / "review").iterdir()).read_text())
    assert "differs from Sure" in note["reason"]


def test_market_price_is_filled_in_on_trades_posted_without_it(tmp_path, sure):  # noqa: F811
    raw = tmp_path / "raw"
    (raw / "etrade/2026").mkdir(parents=True)
    (raw / "etrade/2026/stockplan__2026-12-07.csv").write_text(as_csv(ROWS))
    cfg = {"accounts": {"etrade:stockplan": "Test Pension"}, "formats": {"etrade": {"parser": {"csv": "etrade_benefits"}}},
           "securities": {"etrade:stockplan": {"EXC": {"ticker": "EXC|XNYS"}}}}
    loader = lambda: Loader(cfg, raw, tmp_path / "normalized", tmp_path / "review", SureClient(sure.url, KEY))  # noqa: E731
    loader().run()
    ledger = tmp_path / "normalized/.trades.json"
    old = {k: {f: v[f] for f in ("id", "qty", "price")} for k, v in json.loads(ledger.read_text()).items()}
    ledger.write_text(json.dumps(old))                     # as written before market prices existed
    for t in sure.trades:
        t.pop("market_price", None)
    (raw / "etrade/2026/stockplan__2026-12-08.csv").write_text(as_csv(ROWS))
    stats = loader().run()
    assert stats.trades == 0 and len(sure.trades) == 3
    assert [t.get("market_price") for t in sure.trades] == ["40.0000", "42.0000", None]
