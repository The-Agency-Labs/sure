"""CSV downloads sent through Sure's own importer instead of an ingest parser.

An institution whose format is ``{"parser": "sure_csv", ...}`` keeps its CSV
as the bank wrote it. The loader sends only the rows Sure has not had yet to
``POST /api/v1/imports`` (Sure's TransactionImport or TradeImport), with the
column labels from the format, and publishes it.

Format keys:
  type      "TransactionImport" (default) or "TradeImport"
  columns   Sure's import options: date_col_label, amount_col_label,
            name_col_label, date_format, signage_convention, ...
  only      {"<column>": "<value>" | ["<value>", ...]}: rows to keep
  skip      {"<column>": ...}: rows to leave out (checked after `only`)

A row is known by the SHA-256 of its cells, so a later download that repeats
earlier rows sends only the new ones.
"""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
from pathlib import Path

from .parsers import ParseError

DATE_FORMATS = ("%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y", "%d/%m/%Y", "%d %b %Y", "%b %d, %Y", "%Y-%m-%dT%H:%M:%S")


def read(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    text = path.read_text(encoding="utf-8-sig")
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise ParseError(f"{path.name}: no header row")
    return list(reader.fieldnames), list(reader)


def _matches(row: dict[str, str], rule: dict) -> bool:
    for column, wanted in rule.items():
        values = wanted if isinstance(wanted, list) else [wanted]
        if (row.get(column) or "").strip() not in values:
            return False
    return True


def select(rows: list[dict[str, str]], fmt: dict) -> list[dict[str, str]]:
    only, skip = fmt.get("only"), fmt.get("skip")
    return [r for r in rows if (not only or _matches(r, only)) and not (skip and _matches(r, skip))]


def row_key(header: list[str], row: dict[str, str]) -> str:
    return hashlib.sha256("\x1f".join(row.get(h) or "" for h in header).encode()).hexdigest()


def to_csv(header: list[str], rows: list[dict[str, str]]) -> str:
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=header, extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue()


def iso_date(text: str) -> str | None:
    text = (text or "").strip()
    for fmt in DATE_FORMATS:
        try:
            return dt.datetime.strptime(text[: len(dt.datetime.now().strftime(fmt))] if "T" in fmt else text, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def dates(path: Path, fmt: dict) -> list[str]:
    column = (fmt.get("columns") or {}).get("date_col_label")
    if not column:
        raise ParseError("sure_csv format needs columns.date_col_label")
    header, rows = read(path)
    if column not in header:
        raise ParseError(f"{path.name}: no {column!r} column")
    return sorted(d for d in (iso_date(r.get(column, "")) for r in select(rows, fmt)) if d)
