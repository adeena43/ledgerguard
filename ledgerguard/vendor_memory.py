"""Time-aware vendor memory (proposal Objective 5).

Two implementations with the same interface:
  * DbMemory   - reads Supabase (vendors, vendor_bank_history, vendor_disputes, invoices_seen). Used in the pipeline.
  * JsonMemory - reads data/vendors.json (the same data seed_db loads). Used for offline tests, no database.

Time-aware rule: an account counts as "on record for date D" only if it was valid on D (valid_from..valid_to)
AND we had recorded it by D (recorded_at <= D) AND it is verified. That answers "what did we know on the
invoice date?", so a bank change recorded after the invoice cannot whitewash it.
"""
from __future__ import annotations

import json
from abc import ABC, abstractmethod
from datetime import date, datetime
from pathlib import Path
from typing import Any

from .config import settings


def _d(v: Any) -> date | None:
    if v is None or isinstance(v, date) and not isinstance(v, datetime):
        return v
    if isinstance(v, datetime):
        return v.date()
    return date.fromisoformat(str(v)[:10])


def _dt_date(v: Any) -> date | None:
    """recorded_at (timestamp) -> date."""
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.date()
    return datetime.fromisoformat(str(v).replace("Z", "+00:00")).date()


def norm_account(a: str) -> str:
    """Comparable account key: IBAN-like part only, no spaces ('Account PK27 AJHH 1923...' -> 'PK27AJHH1923...')."""
    from .sanity import account_key
    return account_key(a)


class VendorMemory(ABC):
    @abstractmethod
    def vendor(self, vendor_id: str) -> dict | None: ...

    @abstractmethod
    def all_vendors(self) -> list[dict]: ...

    @abstractmethod
    def bank_history(self, vendor_id: str) -> list[dict]: ...

    @abstractmethod
    def disputes(self, vendor_id: str) -> list[dict]: ...

    @abstractmethod
    def invoices(self, vendor_id: str, invoice_number: str, exclude_set: str | None = None) -> list[dict]: ...

    def record_invoice(self, **row: Any) -> None:  # only the DB memory persists
        pass

    # ---- time-aware queries (shared)
    def accounts_on(self, vendor_id: str, on: date) -> list[dict]:
        """Verified accounts valid on `on` AND already recorded by `on`."""
        out = []
        for b in self.bank_history(vendor_id):
            vf, vt, rec = _d(b["valid_from"]), _d(b["valid_to"]), _dt_date(b["recorded_at"])
            if b.get("verified") and vf <= on and (vt is None or on <= vt) and (rec is None or rec <= on):
                out.append(b)
        return out

    def find_account(self, vendor_id: str, account: str) -> dict | None:
        """Any history row (current or old) with this account number."""
        k = norm_account(account)
        return next((b for b in self.bank_history(vendor_id) if norm_account(b["account_number"]) == k), None)


# ------------------------------------------------------------------ JSON (offline)
class JsonMemory(VendorMemory):
    def __init__(self, path: Path | None = None):
        raw = json.loads((path or settings.data_dir / "vendors.json").read_text(encoding="utf-8"))
        self._v = {v["vendor_id"]: v for v in raw}

    def vendor(self, vendor_id):
        v = self._v.get(vendor_id)
        return v and {k: v[k] for k in ("vendor_id", "name", "address", "email")}

    def all_vendors(self):
        return [self.vendor(k) for k in self._v]

    def bank_history(self, vendor_id):
        return list(self._v.get(vendor_id, {}).get("bank_history", []))

    def disputes(self, vendor_id):
        return list(self._v.get(vendor_id, {}).get("disputes", []))

    def invoices(self, vendor_id, invoice_number, exclude_set=None):
        rows = self._v.get(vendor_id, {}).get("history_invoices", [])
        return [{**r, "set_id": None} for r in rows
                if r["invoice_number"].strip().upper() == invoice_number.strip().upper()]


# ------------------------------------------------------------------ Supabase
class DbMemory(VendorMemory):
    def __init__(self):
        from .db import fetch_all, fetch_one, execute  # lazy: JsonMemory works without psycopg
        self._all, self._one, self._exec = fetch_all, fetch_one, execute

    def vendor(self, vendor_id):
        return self._one("select vendor_id, name, address, email from vendors where vendor_id=%s", (vendor_id,))

    def all_vendors(self):
        return self._all("select vendor_id, name, address, email from vendors order by vendor_id")

    def bank_history(self, vendor_id):
        return self._all("select bank_name, account_number, valid_from, valid_to, recorded_at, source, verified "
                         "from vendor_bank_history where vendor_id=%s order by valid_from", (vendor_id,))

    def disputes(self, vendor_id):
        return self._all("select invoice_number, issue_type, outcome, decided_at from vendor_disputes "
                         "where vendor_id=%s order by decided_at", (vendor_id,))

    def invoices(self, vendor_id, invoice_number, exclude_set=None):
        return self._all(
            "select set_id, invoice_number, invoice_date, total, bank_account, status, recorded_at "
            "from invoices_seen where vendor_id=%s and upper(trim(invoice_number))=upper(trim(%s)) "
            "and set_id is distinct from %s order by recorded_at", (vendor_id, invoice_number, exclude_set))

    def record_invoice(self, *, set_id: str, vendor_id: str, invoice_number: str, invoice_date: str | None,
                       total: float | None, bank_account: str | None, status: str = "pending") -> None:
        """Register a processed invoice so later duplicates are caught. Re-running the same set replaces its row."""
        self._exec("delete from invoices_seen where set_id=%s", (set_id,))
        self._exec("insert into invoices_seen (set_id, vendor_id, invoice_number, invoice_date, total, "
                   "bank_account, status) values (%s,%s,%s,%s,%s,%s,%s)",
                   (set_id, vendor_id, invoice_number, invoice_date, total, bank_account, status))


def get_memory(kind: str = "db") -> VendorMemory:
    return DbMemory() if kind == "db" else JsonMemory()
