"""Parsers turn one raw file into canonical records (and, optionally, the
statement's opening/closing balances or a point-in-time balance)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from ..canonical import Record


class ParseError(ValueError):
    pass


@dataclass
class BalanceUpdate:
    account_ref: str
    date: str
    amount: Decimal
    raw_file: str


@dataclass
class TradeLine:
    """Units of a fund bought or sold, next to the cash record it came with.
    `external_id` is the record's id + ":trade"; `amount` is the record's
    signed cash amount (positive = money went into the fund)."""

    external_id: str
    account_ref: str
    date: str
    fund: str
    units: Decimal
    unit_price: Decimal
    amount: Decimal
    currency: str
    activity: str = ""
    market_price: Decimal | None = None  # e.g. an ESPP purchase's FMV, for gains excluding the discount


@dataclass
class Holding:
    """A statement's position at period end: `units` of `fund` costing `cost`
    in total. `period_start` dates a one-time opening position."""

    account_ref: str
    date: str
    fund: str
    units: Decimal
    cost: Decimal
    period_start: str
    currency: str = "USD"


@dataclass
class Parsed:
    records: list[Record] = field(default_factory=list)
    opening: Decimal | None = None
    closing: Decimal | None = None
    balance: BalanceUpdate | None = None
    trades: list[TradeLine] = field(default_factory=list)
    holdings: list[Holding] = field(default_factory=list)


def account_ref_from(path: Path) -> str:
    """Raw files are named ``<account_ref>__<anything>.<ext>`` by the scraper."""
    ref, sep, _ = path.name.partition("__")
    if not sep or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,40}", ref):
        raise ParseError(f"{path.name}: file name must start with '<account_ref>__'")
    return ref


MARKED_AMOUNT = re.compile(r"([-+(]?) ?([\d.,][\d., ]*?) ?([-+)]|CR|DR)?", re.IGNORECASE)


def parse_money(text: str, sign: int = 1) -> Decimal | None:
    """'1,234.56', '$1 234,56', '(12.00)', '-12.00', '12.00-', '12.00 CR', '12.00 DR' -> Decimal; '' -> None.

    ``sign`` is the file's convention: +1 if plain amounts are money in, -1 if
    they are charges (a minus or parentheses then mean money in). CR and DR say
    it outright, money in and money out, whatever the convention. More than one
    mark, or half a pair of parentheses, is refused.
    """
    t = " ".join(text.split())
    t = re.sub(r"(?i)^(total\s+)?(balance|solde|value|valeur)\s*:?\s*", "", t)
    t = t.strip().replace(" ", " ").replace("$", "").replace("CAD", "").replace("USD", "").strip()
    if not t:
        return None
    m = MARKED_AMOUNT.fullmatch(" ".join(t.split()))
    if not m:
        raise ParseError(f"not an amount: {text!r}")
    before, t, after = m.group(1), m.group(2), (m.group(3) or "").upper()
    if (before == "(") != (after == ")") or (before and after and before != "("):
        raise ParseError(f"ambiguous amount: {text!r}")
    if re.fullmatch(r"\d{1,3}(?:[ .]\d{3})*,\d{2}", t):  # French: 1 234,56
        t = t.replace(" ", "").replace(".", "").replace(",", ".")
    else:
        t = t.replace(",", "").replace(" ", "")
    try:
        value = Decimal(t)
    except InvalidOperation:
        raise ParseError(f"not an amount: {text!r}") from None
    if after in ("CR", "DR"):
        return value if after == "CR" else -value
    return -value if (before in ("-", "(") or after == "-") != (sign < 0) else value


def parse_one_way(text: str, sign: int) -> Decimal | None:
    """An amount whose column or activity already says money in (+1) or out (-1).

    A negative amount of money in is money out (a reversal). A negative amount
    of money out is refused: it could be a refund, or a charge printed with its
    minus."""
    value = parse_money(text, sign)
    if value is not None and sign < 0 < value:
        raise ParseError(f"ambiguous amount for money out: {text!r}")
    return value


DATE_FORMATS = ("%Y-%m-%d", "%m/%d/%Y", "%d/%m/%Y", "%Y/%m/%d", "%d %b %Y", "%b %d, %Y", "%d-%b-%Y", "%m/%d/%y")


def pick_date_format(values: list[str], preferred: tuple[str, ...] = DATE_FORMATS) -> str:
    """The first format that parses every value. Ambiguous files (all days <= 12)
    resolve to whichever of m/d and d/m comes first in ``preferred``."""
    for fmt in preferred:
        try:
            for v in values:
                datetime.strptime(v.strip(), fmt)
        except ValueError:
            continue
        return fmt
    raise ParseError(f"no date format fits {values[:3]!r}")


def to_iso(value: str, fmt: str) -> str:
    return datetime.strptime(value.strip(), fmt).date().isoformat()


def check_dates(records: list[Record], today: date | None = None) -> None:
    today = today or date.today()
    for r in records:
        d = date.fromisoformat(r.date)
        if d > today or d.year < 2000:
            raise ParseError(f"implausible date {r.date}: wrong date format?")
