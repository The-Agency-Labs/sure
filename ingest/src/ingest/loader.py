"""Parse new raw files, check them, write canonical JSONL, load into Sure.

A ledger (``normalized/.ledger.json``) remembers which raw files have loaded so
nightly runs don't replay history. Overlap between files is expected (each
scrape pulls the last ~30 days) and handled by ``source`` + ``external_id``.

A file whose opening balance + transactions != closing balance is flagged in
``review/`` and not loaded.

Investment accounts listed under ``securities`` in the config also get trades:
each parsed TradeLine becomes a buy/sell of the security its fund maps to.
  {"ticker": "VFV|XTSE", "proxy": true}  a listed stand-in priced by Sure's
      provider: the trade is sized by value (cash / the stand-in's close that
      day, from ``prices_dir``, written by deploy/ingest/proxy-prices.sh).
  {"manual_ticker": "..."}  an offline security at the fund's own units and
      unit price.
Lines are merged into one trade per security, day and side (two contributions
into the same fund on a payday are one buy), with a note listing the fund's
own lines. Sure's trade API has no external_id, so ``normalized/.trades.json``
remembers each merged trade (id, qty, price); a later file with a different
total for that day updates the trade instead of adding one. If the file is
lost, existing trades are matched on date, ticker and quantity.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import importlib
import json
import logging
import os
import re
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from . import sure_csv
from .parsers import Holding, ParseError, Parsed, TradeLine, account_ref_from, parse_money
from .sure import SureClient

log = logging.getLogger("ingest.loader")

# Originals Sure's Account Statements inbox accepts.
STATEMENT_SUFFIXES = {".pdf", ".csv", ".xlsx"}

PARSERS = {
    "simplii": "ingest.parsers.simplii",
    "mapped_csv": "ingest.parsers.mapped_csv",
    "sunlife_pdf": "ingest.parsers.sunlife",
    "captured_balance": "ingest.parsers.captured_balance",
    "sunlife_web": "ingest.parsers.sunlife_web",
    "etrade_pdf": "ingest.parsers.etrade",
    "etrade_benefits": "ingest.parsers.etrade_benefits",
}

DISPLAY_NAMES = {"sunlife": "Sun Life", "etrade": "E*TRADE", "simplii": "Simplii", "amex": "Amex"}


@dataclass
class LoadStats:
    files: int = 0
    created: int = 0
    existing: int = 0
    balances: int = 0
    trades: int = 0
    review: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def _money(value) -> Decimal:
    """Sure formats prices as money ("$12.50", "US$12.50", "C$1,234.00")."""
    digits = re.sub(r"[^\d.,()-]", "", str(value or "0")) or "0"
    return parse_money(digits) or Decimal(0)


class Loader:
    def __init__(self, config: dict, raw_root: Path, normalized_root: Path, review_root: Path, client: SureClient | None):
        self.config = config
        self.raw_root = raw_root
        self.normalized_root = normalized_root
        self.review_root = review_root
        self.client = client
        self.ledger_path = normalized_root / ".ledger.json"
        self.ledger = json.loads(self.ledger_path.read_text()) if self.ledger_path.exists() else {}
        self._account_ids: dict[str, str] | None = None
        self.trades_path = normalized_root / ".trades.json"
        self.trade_ledger = json.loads(self.trades_path.read_text()) if self.trades_path.exists() else {}
        self.sent_rows_path = normalized_root / ".sure_csv_rows.json"
        self.sent_rows = json.loads(self.sent_rows_path.read_text()) if self.sent_rows_path.exists() else {}
        self.prices_root = Path(config.get("prices_dir", "/srv/ingest-state/prices"))
        self._existing_trades: dict[str, list[dict]] = {}

    # -- helpers -------------------------------------------------------------

    def _save_ledger(self) -> None:
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.ledger_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.ledger, indent=2, sort_keys=True))
        os.replace(tmp, self.ledger_path)

    def account_id(self, institution: str, account_ref: str) -> str:
        key = f"{institution}:{account_ref}"
        name = (self.config.get("accounts", {}).get(key) or "").strip()
        if not name:
            raise ParseError(f"no Sure account mapped for {key} in loader config 'accounts'")
        if self._account_ids is None:
            # Names compare without surrounding spaces: "Simplii " in Sure is "Simplii".
            self._account_ids = {a["name"].strip(): a["id"] for a in self.client.accounts()}
        if name not in self._account_ids:
            raise ParseError(f"Sure has no account named {name!r} (mapped from {key})")
        return self._account_ids[name]

    def parse(self, institution: str, path: Path) -> Parsed:
        fmt = dict(self.config.get("formats", {}).get(institution) or {})
        if not fmt:
            raise ParseError(f"no format configured for {institution}")
        parser = fmt.pop("parser")
        if parser == "sure_csv":
            raise ParseError(f"{institution} goes through Sure's importer, not an ingest parser")
        if isinstance(parser, dict):  # one institution, several file kinds: {"json": ..., "pdf": ...}
            ext = path.suffix.lstrip(".").lower()
            if ext not in parser:
                raise ParseError(f"no parser configured for .{ext} files from {institution}")
            parser = parser[ext]
        module = importlib.import_module(PARSERS[parser])
        return module.parse(path, institution=institution, **fmt)

    def format_of(self, institution: str) -> dict:
        return dict(self.config.get("formats", {}).get(institution) or {})

    def is_sure_csv(self, institution: str) -> bool:
        return self.format_of(institution).get("parser") == "sure_csv"

    def covered_dates(self, institution: str, path: Path) -> list[str]:
        """The dates a file covers, for intake to name it."""
        if self.is_sure_csv(institution):
            return sure_csv.dates(path, self.format_of(institution))
        from .intake import covered_dates

        return covered_dates(self.parse(institution, path))

    @staticmethod
    def balance_problem(parsed: Parsed) -> str | None:
        if parsed.opening is None or parsed.closing is None:
            return None
        total = parsed.opening + sum((r.amount for r in parsed.records), Decimal(0))
        if total != parsed.closing:
            return f"opening {parsed.opening} + transactions {total - parsed.opening} = {total}, statement says {parsed.closing}"
        return None

    def _flag(self, rel: str, reason: str, stats: LoadStats) -> None:
        self.review_root.mkdir(parents=True, exist_ok=True)
        note = self.review_root / (rel.replace("/", "_") + ".json")
        note.write_text(json.dumps({"raw_file": rel, "reason": reason, "flagged_at": dt.datetime.now().isoformat(timespec="seconds")}, indent=2))
        self.ledger[rel] = {"status": "review", "reason": reason}
        stats.review.append(rel)
        log.warning("review: %s: %s", rel, reason)

    # -- main ----------------------------------------------------------------

    def pending_files(self) -> list[tuple[str, Path]]:
        out = []
        for path in sorted(self.raw_root.glob("*/*/*")):
            if not path.is_file() or path.name.startswith("."):
                continue
            rel = str(path.relative_to(self.raw_root))
            entry = self.ledger.get(rel, {})
            institution = path.parts[-3]
            # Loaded before trades existed for this institution: run once more
            # for the trades (its transactions come back "already present").
            catch_up = entry.get("status") == "loaded" and "trades" not in entry and self._has_securities(institution)
            if entry.get("status") in ("loaded", "review") and not catch_up:
                continue
            out.append((institution, path))
        return out

    # -- trades ----------------------------------------------------------------

    def _has_securities(self, institution: str) -> bool:
        return any(k.startswith(f"{institution}:") for k in self.config.get("securities", {}))

    def _security_for(self, institution: str, line: TradeLine) -> dict | None:
        funds = self.config.get("securities", {}).get(f"{institution}:{line.account_ref}")
        if funds is None:
            return None
        sec = funds.get(line.fund)
        if sec is None:
            raise ParseError(f"no security mapped for fund {line.fund!r} in loader config 'securities'")
        return sec

    def _close(self, ticker: str, date: str) -> Decimal:
        """The stand-in's close on `date`, or the last one before it (weekends,
        holidays) within 7 days."""
        f = self.prices_root / (ticker.replace("|", "_") + ".json")
        if not f.exists():
            raise ParseError(f"no prices for {ticker}: run proxy-prices.sh first")
        closes = json.loads(f.read_text())["closes"]
        day = dt.date.fromisoformat(date)
        for back in range(8):
            d = (day - dt.timedelta(days=back)).isoformat()
            if d in closes:
                return Decimal(str(closes[d]))
        raise ParseError(f"no {ticker} close within a week before {date}")

    def _already_posted(self, account_id: str, date: str, ticker: str, qty: Decimal) -> str | None:
        if account_id not in self._existing_trades:
            self._existing_trades[account_id] = self.client.trades(account_id)
        symbol = ticker.split("|")[0].upper()
        for t in self._existing_trades[account_id]:
            if (t.get("date") == date and ((t.get("security") or {}).get("ticker") or "").upper() == symbol
                    and abs(abs(Decimal(str(t.get("qty") or 0))) - qty) < Decimal("0.000001")):
                return str(t.get("id"))
        return None

    def plan_trades(self, institution: str, parsed: Parsed) -> list[dict]:
        """What the TradeLines become in Sure: one trade per security, day and
        side (raises on an unmapped fund)."""
        groups: dict[tuple, list[tuple[TradeLine, dict]]] = {}
        for line in parsed.trades:
            sec = self._security_for(institution, line)
            if sec is None:
                continue
            side = "buy" if line.amount > 0 else "sell"
            symbol = sec.get("ticker") or sec.get("manual_ticker")
            groups.setdefault((line.account_ref, line.date, symbol, side), []).append((line, sec))
        out = []
        for (account_ref, date, symbol, side), members in groups.items():
            sec = members[0][1]
            cash = sum((abs(l.amount) for l, _ in members), Decimal(0))
            if sec.get("proxy"):
                price = self._close(sec["ticker"], date)
                qty = (cash / price).quantize(Decimal("0.000001"))
            else:
                qty = sum((l.units for l, _ in members), Decimal(0))
                price = (cash / qty).quantize(Decimal("0.0001")) if qty else members[0][0].unit_price
            fund = members[0][0].fund
            # Market value per share (ESPP: purchase-date FMV), weighted like the
            # price; only when every merged line has one.
            market = None
            if all(l.market_price is not None for l, _ in members):
                units = sum((l.units for l, _ in members), Decimal(0))
                if units:
                    market = (sum((l.units * l.market_price for l, _ in members), Decimal(0)) / units).quantize(Decimal("0.0001"))
            note = DISPLAY_NAMES.get(institution, institution.title()) + ": " + fund + " | " + "; ".join(
                f"{l.activity or side} {l.units} units at ${l.unit_price}"
                + (f" (market value ${l.market_price})" if l.market_price is not None else "") for l, _ in members)
            out.append({
                "key": f"{institution}:{account_ref}:{date}:{symbol}:{side}", "date": date, "side": side,
                "qty": qty, "price": price, "currency": members[0][0].currency, "account_ref": account_ref,
                "ticker": sec.get("ticker"), "manual_ticker": sec.get("manual_ticker"), "notes": note,
                "market_price": market,
            })
        return out

    def post_trades(self, institution: str, plan: list[dict]) -> tuple[int, int]:
        created = existing = 0
        for t in plan:
            market = t.get("market_price")
            known = self.trade_ledger.get(t["key"])
            if isinstance(known, dict):
                fields = {}
                if Decimal(known["qty"]) != t["qty"] or Decimal(known["price"]) != t["price"]:
                    fields.update(qty=t["qty"], price=t["price"], notes=t["notes"])
                if market is not None and known.get("market_price") != str(market):
                    fields["market_price"] = market  # also fills it in on trades posted before it existed
                if fields:
                    self.client.update_trade(known["id"], **fields)
                    known.update(qty=str(t["qty"]), price=str(t["price"]))
                    if market is not None:
                        known["market_price"] = str(market)
                    self._save_trades()
                existing += 1
                continue
            account_id = self.account_id(institution, t["account_ref"])
            symbol = t["ticker"] or t["manual_ticker"]
            found = self._already_posted(account_id, t["date"], symbol, t["qty"])
            if found:
                existing += 1
                trade_id = found
                if market is not None:
                    self.client.update_trade(trade_id, market_price=market)
            else:
                trade_id = self.client.post_trade(
                    account_id, date=t["date"], side=t["side"], qty=t["qty"], price=t["price"],
                    currency=t["currency"], ticker=t["ticker"], manual_ticker=t["manual_ticker"])
                # Create takes neither notes nor (on a stock Sure) market_price; a Sure
                # without the field drops it as an unpermitted parameter.
                self.client.update_trade(trade_id, notes=t["notes"], **({"market_price": market} if market is not None else {}))
                created += 1
            self.trade_ledger[t["key"]] = {"id": trade_id, "qty": str(t["qty"]), "price": str(t["price"])}
            if market is not None:
                self.trade_ledger[t["key"]]["market_price"] = str(market)
            self._save_trades()
        return created, existing

    def reconcile_holdings(self, institution: str, parsed: Parsed) -> str | None:
        """Check Sure's share count against each statement holding. History
        comes from loading the statements in order; a mismatch (a missing
        statement, an unparsed activity) is reported, never patched over."""
        for h in parsed.holdings:
            sec = self._security_for(institution, TradeLine("", h.account_ref, h.date, h.fund, h.units, Decimal(0), h.cost, ""))
            if sec is None:
                continue
            symbol = (sec.get("ticker") or sec.get("manual_ticker")).split("|")[0].upper()
            account_id = self.account_id(institution, h.account_ref)
            held = sum((Decimal(str(t.get("qty") or 0)) for t in self.client.trades(account_id)
                        if ((t.get("security") or {}).get("ticker") or "").upper() == symbol and str(t.get("date")) <= h.date),
                       Decimal(0))
            if abs(h.units - held) >= Decimal("0.0001"):
                return (f"{h.fund}: the statement's share count on {h.date} differs from Sure's "
                        "(an earlier statement not loaded yet, or activity this parser skipped?)")
        return None

    def _save_trades(self) -> None:
        tmp = self.trades_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.trade_ledger, indent=2, sort_keys=True))
        os.replace(tmp, self.trades_path)

    # -- statements and Sure's importer ----------------------------------------

    def uploads_statements(self) -> bool:
        return bool(self.config.get("statements", {}).get("upload"))

    def file_statement(self, institution: str, path: Path, rel: str) -> None:
        """Files the loaded original in Sure's Account Statements inbox, on the
        account it belongs to. A failure is logged and retried on the next run."""
        if not self.uploads_statements() or path.suffix.lower() not in STATEMENT_SUFFIXES:
            return
        try:
            account_id = self.account_id(institution, account_ref_from(path))
            created, _ = self.client.upload_statement(path, account_id)
            self.ledger[rel]["statement"] = "filed" if created else "already filed"
        except Exception as exc:  # noqa: BLE001 - the transactions are in; only the copy is missing
            log.error("statement upload failed for %s: %s", rel, exc)

    def load_sure_csv(self, institution: str, path: Path, rel: str, stats: LoadStats, dry_run: bool) -> None:
        fmt = self.format_of(institution)
        try:
            header, rows = sure_csv.read(path)
            account_ref = account_ref_from(path)
        except (ParseError, ValueError, UnicodeDecodeError) as exc:
            self._flag(rel, f"parse failed: {exc}", stats)
            return
        key = f"{institution}:{account_ref}"
        sent = set(self.sent_rows.get(key, []))
        new = [r for r in sure_csv.select(rows, fmt) if sure_csv.row_key(header, r) not in sent]
        if dry_run:
            log.info("dry run: %s -> %d new rows for Sure's importer", rel, len(new))
            return
        try:
            if new:
                account_id = self.account_id(institution, account_ref)
                self.client.create_import(kind=fmt.get("type", "TransactionImport"), account_id=account_id,
                                          csv=sure_csv.to_csv(header, new), columns=fmt.get("columns") or {})
        except Exception as exc:  # noqa: BLE001 - nothing recorded, so the next run sends the same rows
            stats.errors.append(f"{rel}: {exc}")
            log.error("Sure import failed for %s: %s", rel, exc)
            return
        self.sent_rows[key] = sorted(sent | {sure_csv.row_key(header, r) for r in new})
        self._save_sent_rows()
        stats.created += len(new)
        self.ledger[rel] = {
            "status": "loaded",
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "imported_rows": len(new),
            "loaded_at": dt.datetime.now().isoformat(timespec="seconds"),
        }
        self.file_statement(institution, path, rel)
        log.info("%s: %d new rows sent to Sure's importer", rel, len(new))

    def _save_sent_rows(self) -> None:
        self.sent_rows_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.sent_rows_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.sent_rows, indent=1, sort_keys=True))
        os.replace(tmp, self.sent_rows_path)

    def run(self, dry_run: bool = False) -> LoadStats:
        stats = LoadStats()
        for institution, path in self.pending_files():
            rel = str(path.relative_to(self.raw_root))
            stats.files += 1
            if self.is_sure_csv(institution):
                self.load_sure_csv(institution, path, rel, stats, dry_run)
                continue
            try:
                parsed = self.parse(institution, path)
            except (ParseError, ValueError, KeyError) as exc:
                self._flag(rel, f"parse failed: {exc}", stats)
                continue
            problem = self.balance_problem(parsed)
            if problem:
                self._flag(rel, problem, stats)
                continue
            try:
                plan = self.plan_trades(institution, parsed)
            except ParseError as exc:
                self._flag(rel, str(exc), stats)
                continue

            out = self.normalized_root / institution / (path.stem + ".jsonl")
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text("".join(r.to_json() + "\n" for r in parsed.records))
            if dry_run:
                log.info("dry run: %s -> %d records, %d trades", rel, len(parsed.records), len(plan))
                continue

            try:
                created = existing = 0
                for record in parsed.records:
                    res = self.client.post_transaction(record, self.account_id(institution, record.account_ref))
                    created += res.created
                    existing += not res.created
                t_created, t_existing = self.post_trades(institution, plan)
                stats.trades += t_created
                drift = self.reconcile_holdings(institution, parsed)
                if parsed.balance:
                    b = parsed.balance
                    self.client.post_valuation(self.account_id(institution, b.account_ref), b.date, b.amount, f"{institution} statement")
                    stats.balances += 1
            except Exception as exc:  # noqa: BLE001 - leave the file pending; next run retries idempotently
                stats.errors.append(f"{rel}: {exc}")
                log.error("load failed for %s: %s", rel, exc)
                continue
            stats.created += created
            stats.existing += existing
            if drift:
                self._flag(rel, drift, stats)
                continue
            self.ledger[rel] = {
                "status": "loaded",
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "created": created,
                "existing": existing,
                "loaded_at": dt.datetime.now().isoformat(timespec="seconds"),
            }
            if self._has_securities(institution):
                self.ledger[rel]["trades"] = t_created + t_existing
            self.file_statement(institution, path, rel)
            log.info("%s: %d new, %d already present; trades %d new, %d already posted", rel, created, existing, t_created, t_existing)
        if not dry_run:
            self._save_ledger()
        return stats
