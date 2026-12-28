"""Minimal Sure API client (``X-Api-Key``, ``/api/v1``)."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from decimal import Decimal

from .canonical import Record, format_amount


class SureError(RuntimeError):
    def __init__(self, status: int, body: str):
        super().__init__(f"Sure API {status}: {body[:300]}")
        self.status = status
        self.body = body

    def body_json(self) -> dict:
        try:
            return json.loads(self.body)
        except ValueError:
            return {}


@dataclass
class PostResult:
    created: bool  # True: 201, new; False: 200, already there (idempotent replay)
    id: str


class SureClient:
    def __init__(self, base_url: str, api_key: str, timeout: float = 30):
        self.base = base_url.rstrip("/")
        self._key = api_key
        self.timeout = timeout

    def _request(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(f"{self.base}{path}", data=data, method=method)
        req.add_header("X-Api-Key", self._key)
        req.add_header("Accept", "application/json")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return resp.status, json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as exc:
            raise SureError(exc.code, exc.read().decode(errors="replace")) from None

    def accounts(self) -> list[dict]:
        out, page = [], 1
        while True:
            _, data = self._request("GET", f"/api/v1/accounts?page={page}&per_page=100")
            out += data.get("accounts", [])
            if page >= int(data.get("pagination", {}).get("total_pages", 1)):
                return out
            page += 1

    def post_transaction(self, record: Record, account_id: str) -> PostResult:
        nature = "income" if record.amount > 0 else "expense"
        body = {
            "transaction": {
                "account_id": account_id,
                "date": record.date,
                "amount": format_amount(abs(record.amount)),
                "nature": nature,
                "name": record.description,
                "currency": record.currency,
                "source": f"ingest:{record.source}",
                "external_id": record.external_id,
            }
        }
        status, data = self._request("POST", "/api/v1/transactions", body)
        if status not in (200, 201):
            raise SureError(status, json.dumps(data))
        return PostResult(created=status == 201, id=str(data.get("id", "")))

    def post_trade(self, account_id: str, *, date: str, side: str, qty: Decimal, price: Decimal, currency: str,
                   ticker: str | None = None, manual_ticker: str | None = None) -> str:
        """Create a buy/sell. `ticker` is "SYMBOL|MIC" (priced by Sure's provider);
        `manual_ticker` makes an offline security priced from its trades."""
        trade = {"account_id": account_id, "date": date, "type": side, "qty": str(qty), "price": str(price), "currency": currency}
        trade.update({"ticker": ticker} if ticker else {"manual_ticker": manual_ticker})
        status, data = self._request("POST", "/api/v1/trades", {"trade": trade})
        if status not in (200, 201):
            raise SureError(status, json.dumps(data))
        return str(data.get("id", ""))

    def update_trade(self, trade_id: str, **fields) -> None:
        body = {"trade": {k: (str(v) if isinstance(v, Decimal) else v) for k, v in fields.items()}}
        status, data = self._request("PATCH", f"/api/v1/trades/{trade_id}", body)
        if status != 200:
            raise SureError(status, json.dumps(data))

    def delete_trade(self, trade_id: str) -> None:
        status, data = self._request("DELETE", f"/api/v1/trades/{trade_id}")
        if status not in (200, 204, 404):
            raise SureError(status, json.dumps(data))

    def trades(self, account_id: str) -> list[dict]:
        out, page = [], 1
        while True:
            status, data = self._request("GET", f"/api/v1/trades?account_id={account_id}&page={page}&per_page=100")
            if status != 200:
                raise SureError(status, json.dumps(data))
            out += data.get("trades", [])
            if page >= int(data.get("pagination", {}).get("total_pages", 1) or 1):
                return out
            page += 1

    def post_valuation(self, account_id: str, date: str, amount: Decimal, notes: str) -> PostResult:
        body = {
            "valuation": {"account_id": account_id, "date": date, "amount": format_amount(amount), "notes": notes},
            "upsert": True,
        }
        status, data = self._request("POST", "/api/v1/valuations", body)
        return PostResult(created=status == 201, id=str(data.get("id", "")))

    def last_transaction_date(self, account_id: str) -> str | None:
        """Date of the account's newest transaction (the API lists newest first)."""
        status, data = self._request("GET", f"/api/v1/transactions?account_id={account_id}&per_page=1")
        if status != 200:
            raise SureError(status, json.dumps(data))
        rows = data.get("transactions", [])
        return rows[0].get("date") if rows else None

    def upload_statement(self, path, account_id: str) -> tuple[bool, str]:
        """Files a statement in Sure's Account Statements inbox, linked to the
        account. Returns (created, id); an identical file already there is
        (False, its id), not an error."""
        try:
            status, data = self._multipart("POST", "/api/v1/account_statements", {"account_id": account_id}, path)
        except SureError as exc:
            if exc.status == 409:  # already there, uploaded by someone this key cannot see
                return False, ""
            raise
        # 200 is a duplicate the key can see: the stored statement comes back.
        return status == 201, str((data.get("data") or {}).get("id", ""))

    def create_import(self, *, kind: str, account_id: str, csv: str, columns: dict, publish: bool = True) -> str:
        """Sends CSV rows through Sure's own importer (TransactionImport,
        TradeImport) with the given column labels and options."""
        fields = {"type": kind, "account_id": account_id, "raw_file_content": csv, **columns}
        if publish:
            fields["publish"] = "true"
        status, data = self._request("POST", "/api/v1/imports", fields)
        if status not in (200, 201):
            raise SureError(status, json.dumps(data))
        return str((data.get("data") or data).get("id", ""))

    def _multipart(self, method: str, path: str, fields: dict, file_path) -> tuple[int, dict]:
        from pathlib import Path
        import mimetypes
        import uuid

        file_path = Path(file_path)
        boundary = uuid.uuid4().hex
        content_type = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
        parts = []
        for name, value in fields.items():
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{file_path.name}"\r\n'
            f"Content-Type: {content_type}\r\n\r\n".encode() + file_path.read_bytes() + b"\r\n"
        )
        parts.append(f"--{boundary}--\r\n".encode())
        req = urllib.request.Request(f"{self.base}{path}", data=b"".join(parts), method=method)
        req.add_header("X-Api-Key", self._key)
        req.add_header("Accept", "application/json")
        req.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return resp.status, json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as exc:
            raise SureError(exc.code, exc.read().decode(errors="replace")) from None
