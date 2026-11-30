"""The Supervisor's audit plan: a LIGHT or a FULL audit path (proposal methodology: "Supervisor agent - plans a
light or full audit path").

Both paths run every deterministic check: Reconciler, Fraud agent, Observer code verification, risk scoring,
hard overrides. A plan never removes a safety check.
  light  routine invoice -> code-only verification, short summaries (fast, no extra LLM calls)
  full   anything unusual -> adds the Observer's LLM support judge (second opinion on every finding) and LLM
         explanations of the findings for the reviewer

FULL when any of these holds (decided from the extraction + vendor memory, before the expensive steps):
  * invoice total >= HIGH_VALUE_THRESHOLD
  * the documents contain text that tries to instruct the AI (prompt-injection scan)
  * the vendor is not in the vendor master
  * the invoice's bank account is not a verified account on record for the invoice date
  * vendor memory could not be read (fail safe)
"""
from __future__ import annotations

from datetime import date
from typing import Any

from .config import settings

PATHS = ("light", "full")


def _value(field: Any) -> Any:
    return field.get("value") if isinstance(field, dict) else getattr(field, "value", None)


def plan_audit(extraction: dict, vendor_id: str, memory: Any, mode: str = "auto",
               high_value: float | None = None) -> dict:
    """{"path": "light" | "full", "reasons": [...], "mode": mode}"""
    if mode in PATHS:
        return {"path": mode, "reasons": [f"path chosen by the user ({mode})"], "mode": mode}
    high_value = settings.high_value_threshold if high_value is None else high_value
    inv = extraction.get("invoice") or {}
    reasons: list[str] = []

    try:
        total = float(_value(inv.get("total")) or 0)
    except (TypeError, ValueError):
        total = 0.0
    if total >= high_value:
        reasons.append(f"high-value invoice (USD {total:,.2f} >= {high_value:,.0f})")
    if extraction.get("injection_hits"):
        reasons.append("documents contain text that tries to instruct the AI")

    try:
        from .vendor_memory import norm_account
        if memory.vendor(vendor_id) is None:
            reasons.append(f"vendor {vendor_id or '?'} is not in the vendor master")
        else:
            acct = str(_value(inv.get("bank_account")) or "")
            try:
                on = date.fromisoformat(str(_value(inv.get("invoice_date")))[:10])
            except ValueError:
                on = date.today()
            known = {norm_account(b["account_number"]) for b in memory.accounts_on(vendor_id, on)}
            if not acct or norm_account(acct) not in known:
                reasons.append("invoice bank account is not a verified account on record for the invoice date")
    except Exception as e:  # noqa: BLE001   cannot check -> be thorough
        reasons.append(f"vendor memory could not be read ({type(e).__name__})")

    if reasons:
        return {"path": "full", "reasons": reasons, "mode": mode}
    return {"path": "light", "mode": mode,
            "reasons": ["routine invoice: registered vendor, verified bank account, below the high-value "
                        "threshold, no injected instructions"]}
