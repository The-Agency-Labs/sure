import json
from decimal import Decimal

import pytest

from ingest.parsers import ParseError
from ingest.parsers.sunlife_web import parse, parse_rows

HEADER = ["Date", "Plan", "Activity/Description"]
ROWS = [
    HEADER,
    ["03 Mar 2025", "DCPP", "Contribution (Member)\nExample Bond Fund (Reg)\n10.00000 units at $12.5000"],
    ["", "", "Contribution (Employer)\nExample Bond Fund (Reg)\n8.00000 units at $12.5000"],
    ["17 Feb 2025", "DCPP", "Administration Fee\nExample Bond Fund (Reg)\n0.40000 units at $12.0000"],
]


def test_rows_become_signed_transactions_with_carried_dates():
    parsed = parse_rows(ROWS, account_ref="pension", raw_file="x")
    got = [(r.date, r.amount, r.description) for r in parsed.records]
    assert got == [
        ("2025-03-03", Decimal("125.00"), "Contribution (Member) - Example Bond Fund (Reg)"),
        ("2025-03-03", Decimal("100.00"), "Contribution (Employer) - Example Bond Fund (Reg)"),
        ("2025-02-17", Decimal("-4.80"), "Administration Fee - Example Bond Fund (Reg)"),
    ]


def test_amount_column_wins_over_units_times_price():
    rows = [HEADER + ["Amount"], ["03 Mar 2025", "DCPP", "Contribution (Member)\nFund\n1 units at $1.00", "$50.00"]]
    assert parse_rows(rows, account_ref="pension", raw_file="x").records[0].amount == Decimal("50.00")


@pytest.mark.parametrize("shown", ["-$50.00", "($50.00)", "$50.00-", "$50.00 DR"])
def test_a_reversed_contribution_is_money_out(shown):
    rows = [HEADER + ["Amount"], ["03 Mar 2025", "DCPP", "Contribution (Member)\nFund\n1 units at $50.00", shown]]
    assert parse_rows(rows, account_ref="pension", raw_file="x").records[0].amount == Decimal("-50.00")


def test_a_negative_fee_goes_to_review():
    rows = [HEADER + ["Amount"], ["03 Mar 2025", "DCPP", "Administration Fee\nFund\n1 units at $1.00", "-$1.00"]]
    with pytest.raises(ParseError, match="ambiguous"):
        parse_rows(rows, account_ref="pension", raw_file="x")


def test_unknown_activity_goes_to_review():
    rows = [HEADER, ["03 Mar 2025", "DCPP", "Mystery Adjustment\nFund\n1 units at $1.00"]]
    with pytest.raises(ParseError):
        parse_rows(rows, account_ref="pension", raw_file="x")


def test_reloading_the_same_rows_gives_the_same_ids():
    a = parse_rows(ROWS, account_ref="pension", raw_file="a").records
    b = parse_rows(ROWS[:2], account_ref="pension", raw_file="b").records
    assert a[0].external_id == b[0].external_id


def test_file_dispatches_tables_and_balances(tmp_path):
    t = tmp_path / "pension__2025-03-05.json"
    t.write_text(json.dumps({"kind": "table", "date": "2025-03-05", "rows": ROWS}))
    assert len(parse(t).records) == 3
    b = tmp_path / "pension__2025-03-05-1.json"
    b.write_text(json.dumps({"kind": "balance", "date": "2025-03-05", "text": "$1,234.56"}))
    assert parse(b).balance.amount == Decimal("1234.56")


def test_adjustment_line_is_a_note_and_the_activity_below_signs_it():
    rows = [
        HEADER + ["Amount"],
        ["13 Apr 2026", "DCPP", "Adjustment eff.13 Mar 26\nContribution (Member)\nExample Bond Fund (Reg)\n2.00000 units at $10.0000", "$20.00"],
        ["", "", "Adjustment eff.13 Mar 26\nAdministration Fee\nExample Bond Fund (Reg)\n0.10000 units at $10.0000", "$1.00"],
    ]
    got = [(r.date, r.amount, r.description) for r in parse_rows(rows, account_ref="pension", raw_file="x").records]
    assert got == [
        ("2026-04-13", Decimal("20.00"), "Contribution (Member) - Example Bond Fund (Reg) (adjustment eff. 13 Mar 26)"),
        ("2026-04-13", Decimal("-1.00"), "Administration Fee - Example Bond Fund (Reg) (adjustment eff. 13 Mar 26)"),
    ]


def test_adjustment_over_an_unknown_activity_still_goes_to_review():
    rows = [HEADER, ["03 Mar 2025", "DCPP", "Adjustment eff.1 Feb 25\nMystery thing\nFund\n1 units at $1.00"]]
    with pytest.raises(ParseError):
        parse_rows(rows, account_ref="pension", raw_file="x")
