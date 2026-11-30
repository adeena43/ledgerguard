"""Deterministic sanity checks on LLM outputs (no LLM, no network).

Citation checks prove a value was copied from the page, but not that it came from the RIGHT line or that
nothing was left out. These checks catch extraction mistakes seen in live runs so the Extractor can retry:
  SERIOUS (trigger a retry, also for cached extractions):
  * the invoice vendor taken from the "Bill To" (buyer) line instead of the supplier header   (SET-0009..)
  * the vendor-name quote does not contain the vendor name (e.g. quote = "INVOICE")           (SET-0014)
  * the invoice lines do not add up to the invoice total: a table row was probably skipped   (SET-0014)
  COSMETIC (retry only during a fresh extraction):
  * a bank account value that is not just the account number (e.g. "Account PK27 ...")
"""
from __future__ import annotations

import re

from .config import settings
from .parsing import normalize
from .schemas import InvoiceX

ACCOUNT_RX = re.compile(r"[A-Z]{2}\d{2}[A-Z0-9]{8,30}")
MONEY_TOL = 0.02


def account_key(a: str) -> str:
    """'Account PK27 AJHH 1923193498493097' -> 'PK27AJHH1923193498493097' (IBAN-like part, no spaces)."""
    s = "".join(str(a).upper().split())
    m = ACCOUNT_RX.search(s)  # first "2 letters + 2 digits + 8-30 alphanumerics" run skips a leading 'ACCOUNT'
    return m.group(0) if m else s


def buyer_issue(inv: InvoiceX) -> str | None:
    """Serious: the supplier name is wrong, so vendor-identity fraud checks would compare the wrong company."""
    buyer = normalize(settings.buyer_name)
    if (buyer and buyer in normalize(inv.vendor_name.value)) or normalize(inv.vendor_name.quote).startswith("bill to"):
        return (f"vendor_name '{inv.vendor_name.value}' is the BUYER from the 'Bill To' line. vendor_name must "
                "be the SUPPLIER who issued the invoice: the company name printed at the top, under 'INVOICE'.")
    return None


def vendor_quote_issue(inv: InvoiceX) -> str | None:
    """Serious: without the right quote the vendor name cannot be checked against the document."""
    v, q = normalize(inv.vendor_name.value), normalize(inv.vendor_name.quote)
    if v and v not in q and v.replace(" ", "") not in q.replace(" ", ""):
        return (f"the quote for vendor_name ('{inv.vendor_name.quote[:60]}') does not contain the name "
                f"'{inv.vendor_name.value}'. Quote the exact line that shows the supplier's name.")
    return None


def lines_total_issue(inv: InvoiceX) -> str | None:
    """Serious: a missing or misread table row hides that line from every reconciliation check."""
    s = round(sum(l.line_total for l in inv.lines) + 1e-9, 2)
    if abs(s - inv.total.value) > MONEY_TOL:
        return (f"the {len(inv.lines)} extracted line totals add up to {s:,.2f}, but the invoice total is "
                f"{inv.total.value:,.2f}. A table row was probably skipped or misread: extract EVERY row of "
                "the item table exactly as printed.")
    return None


def account_issue(inv: InvoiceX) -> str | None:
    """Cosmetic: account_key() already strips the extra words when comparing."""
    if not ACCOUNT_RX.fullmatch("".join(inv.bank_account.value.upper().split())):
        return (f"bank_account '{inv.bank_account.value}' must be the account number only, without words "
                "like 'Account' or the bank name (e.g. 'PK27 AJHH 1923193498493097').")
    return None


def serious_issues(inv: InvoiceX) -> list[str]:
    return [i for i in (buyer_issue(inv), vendor_quote_issue(inv), lines_total_issue(inv)) if i]


def invoice_issues(inv: InvoiceX) -> list[str]:
    return serious_issues(inv) + [i for i in (account_issue(inv),) if i]
