"""E*TRADE at Work statements: parser (made-up text in the real layout) and the
loader's one-time opening position + share-count check."""

import json
from decimal import Decimal

import pytest

from ingest.loader import Loader
from ingest.parsers import ParseError
from ingest.parsers import etrade
from ingest.sure import SureClient

from .test_loader import KEY, sure  # noqa: F401 - fixture

STATEMENT = """\
CLIENT STATEMENT  For the Period November 1-30, 2026
Account Summary
Security Description Quantity Share Price Total Cost Market Value Unrealized Gain/(Loss)
EXAMPLE CORP COM (EXC) 30.000 $40.00 $1,000.00 $1,200.00 $200.00 $0.00 0.00
Dividend: Frequency: 4; Next Payable 1/2/2027; 0.00 from income
ACTIVITY
CASH FLOW ACTIVITY BY DATE
Activity
Date
Settlement
Date Activity Type Description Comments Quantity Price Credits/(Debits)
11/02 Qualified Dividend EXAMPLE CORP COM $5.00
11/02 Dividend Reinvestment EXAMPLE CORP COM REINVEST AS
DIVIDEND REINVESTMENT
0.100 40.00 (4.00)
11/02 Tax Withholding EXAMPLE CORP COM (0.75)
NET CREDITS/(DEBITS) $0.25
MONEY MARKET FUND (MMF) AND BANK DEPOSIT PROGRAM ACTIVITY
Activity
Date Activity Type Description Credits/(Debits)
11/03 Auto Investment BANK DEPOSIT PROGRAM $0.25
TRANSFERS, CORPORATE ACTIONS AND ADDITIONAL ACTIVITY
SECURITY TRANSFERS
Activity
Date Activity Type Security (Ticker) Quantity Value
11/14 Transfer Into Account EXAMPLE CORP COM 10.000 $380.00
MESSAGES
"""


def parse(text):
    return etrade.parse_text(text, account_ref="stockplan", raw_file="x.pdf")


def test_activity_and_holding():
    p = parse(STATEMENT)
    assert [(r.date, r.amount, r.description) for r in p.records] == [
        ("2026-11-02", Decimal("5.00"), "Dividend: EXC"),
        ("2026-11-02", Decimal("-4.00"), "Dividend reinvested in the stock plan: EXC"),   # cash out, not a buy here
        ("2026-11-02", Decimal("-0.75"), "Tax withheld: EXC dividend"),
        ("2026-11-14", Decimal("380.00"), "Shares transferred in: EXC"),
    ]
    assert len(p.trades) == 1
    t = p.trades[0]
    assert (t.fund, t.units, t.unit_price, t.amount) == ("EXC", Decimal("10.000"), Decimal("38.0000"), Decimal("380.00"))
    h = p.holdings[0]
    assert (h.fund, h.units, h.cost, h.date, h.period_start, h.currency) == ("EXC", Decimal("30.000"), Decimal("1000.00"), "2026-11-30", "2026-11-01", "USD")


def test_cost_and_market_value_are_told_apart_by_the_numbers():
    swapped = STATEMENT.replace("$1,000.00 $1,200.00 $200.00", "$1,200.00 $1,000.00 $200.00")
    assert parse(swapped).holdings[0].cost == Decimal("1000.00")


def test_a_loss_in_parentheses():
    for gain in ("($100.00)", "$(100.00)"):
        loss = STATEMENT.replace("$40.00 $1,000.00 $1,200.00 $200.00", "$30.00 $1,000.00 $900.00 " + gain)
        assert parse(loss).holdings[0].cost == Decimal("1000.00")


@pytest.mark.parametrize("change, message", [
    (("$1,200.00 $200.00 ", "$1,200.00 $250.00 "), "doesn't add up"),
    (("11/14 Transfer Into", "11/14 Transfer Out Of"), "outbound"),
    (("11/02 Tax Withholding", "11/02 Margin Interest"), "isn't parsed yet"),
    (("0.100 40.00 (4.00)", "0.200 40.00 (4.00)"), "doesn't add up"),
    (("MESSAGES", "OPTIONS ACTIVITY\n11/20 Sold Put EXAMPLE CORP COM $5.00"), "isn't parsed yet"),
    (("For the Period", "Period"), "For the Period"),
    (("EXAMPLE CORP COM (EXC)", "EXAMPLE CORP COM"), "no holdings row"),
])
def test_anything_unexpected_goes_to_review(change, message):
    with pytest.raises(ParseError, match=message):
        parse(STATEMENT.replace(*change))


def test_period_across_months():
    p = parse(STATEMENT.replace("November 1-30, 2026", "October 30-November 30, 2026"))
    assert (p.holdings[0].period_start, p.holdings[0].date) == ("2026-10-30", "2026-11-30")


# -- loader -------------------------------------------------------------------

def et_setup(tmp_path, monkeypatch):
    monkeypatch.setattr(etrade, "extract_text", lambda path: path.read_text())
    raw = tmp_path / "raw"
    (raw / "etrade/2026").mkdir(parents=True)
    (raw / "etrade/2026/stockplan__2026-12-02.pdf").write_text(STATEMENT)
    cfg = {"accounts": {"etrade:stockplan": "Test Pension"}, "formats": {"etrade": {"parser": "etrade_pdf"}},
           "securities": {"etrade:stockplan": {"EXC": {"ticker": "EXC|XNYS"}}}}
    return raw, cfg


def et_loader(tmp_path, raw, cfg, sure):  # noqa: F811
    return Loader(cfg, raw, tmp_path / "normalized", tmp_path / "review", SureClient(sure.url, KEY))


def test_statements_in_order_build_the_history(tmp_path, monkeypatch, sure):  # noqa: F811
    raw, cfg = et_setup(tmp_path, monkeypatch)
    oct_ = STATEMENT.replace("November 1-30", "October 1-31").split("CASH FLOW ACTIVITY")[0]
    oct_ = oct_.replace("30.000 $40.00 $1,000.00 $1,200.00 $200.00", "20.000 $31.00 $620.00 $620.00 $0.00") + (
        "SECURITY TRANSFERS\n10/03 Transfer into Account EXAMPLE CORP COM 20.000 $620.00\nMESSAGES\n")
    (raw / "etrade/2026/stockplan__2026-11-02.pdf").write_text(oct_)
    stats = et_loader(tmp_path, raw, cfg, sure).run()
    assert stats.files == 2 and not stats.review and not stats.errors
    got = [(t["type"], t["ticker"], t["qty"], t["price"], t["date"]) for t in sure.trades]
    assert got == [("buy", "EXC|XNYS", "20.000", "31.0000", "2026-10-03"), ("buy", "EXC|XNYS", "10.000", "38.0000", "2026-11-14")]
    assert len(sure.entries) == 5   # 2 transfers in, dividend, reinvestment, tax
    assert et_loader(tmp_path, raw, cfg, sure).run().files == 0


def test_a_statement_without_its_history_goes_to_review(tmp_path, monkeypatch, sure):  # noqa: F811
    raw, cfg = et_setup(tmp_path, monkeypatch)   # November alone: 30 held, only 10 explained
    stats = et_loader(tmp_path, raw, cfg, sure).run()
    assert len(stats.review) == 1 and len(sure.trades) == 1
    note = json.loads(next((tmp_path / "review").iterdir()).read_text())
    assert "share count" in note["reason"] and "differs" in note["reason"]


def consistent(raw):
    f = raw / "etrade/2026/stockplan__2026-12-02.pdf"
    f.write_text(f.read_text().replace("30.000 $40.00 $1,000.00 $1,200.00 $200.00", "10.000 $40.00 $380.00 $400.00 $20.00"))


def test_a_later_statement_that_matches_loads_quietly(tmp_path, monkeypatch, sure):  # noqa: F811
    raw, cfg = et_setup(tmp_path, monkeypatch)
    consistent(raw)
    et_loader(tmp_path, raw, cfg, sure).run()
    dec = STATEMENT.replace("November 1-30", "December 1-31").split("CASH FLOW ACTIVITY")[0].replace(
        "30.000 $40.00 $1,000.00 $1,200.00 $200.00", "10.000 $40.00 $380.00 $400.00 $20.00")
    (raw / "etrade/2026/stockplan__2027-01-02.pdf").write_text(dec)
    stats = et_loader(tmp_path, raw, cfg, sure).run()
    assert stats.files == 1 and not stats.review and len(sure.trades) == 1


def test_a_share_count_that_drifts_goes_to_review(tmp_path, monkeypatch, sure):  # noqa: F811
    raw, cfg = et_setup(tmp_path, monkeypatch)
    consistent(raw)
    et_loader(tmp_path, raw, cfg, sure).run()
    dec = STATEMENT.replace("November 1-30", "December 1-31").split("CASH FLOW ACTIVITY")[0]
    dec = dec.replace("30.000 $40.00 $1,000.00 $1,200.00 $200.00", "15.000 $40.00 $580.00 $600.00 $20.00")
    (raw / "etrade/2026/stockplan__2027-01-02.pdf").write_text(dec)
    stats = et_loader(tmp_path, raw, cfg, sure).run()
    assert len(stats.review) == 1 and len(sure.trades) == 1
    note = json.loads(next((tmp_path / "review").iterdir()).read_text())
    assert "differs from Sure" in note["reason"]
