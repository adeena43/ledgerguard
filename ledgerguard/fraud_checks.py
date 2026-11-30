"""Deterministic fraud signals (proposal Objective 5 + Security).

Pure Python over the Extraction and a VendorMemory. Signals:
  bank_change       invoice account is not the verified account on record for the invoice date
  lookalike_vendor  invoice vendor name is close to, but not exactly, the registered vendor name
  vendor_mismatch   invoice vendor name does not match the registered vendor at all / is unknown
  duplicate         invoice number already processed for this vendor (invoices_seen)
  prompt_injection  the documents contain text addressed to an AI system (scanner + extractor)
  recent_bank_change (info)  account on record changed shortly before the invoice
  dispute_history    (info)  vendor has upheld past disputes
"""
from __future__ import annotations

from datetime import timedelta

from rapidfuzz import fuzz

from .checks import to_date
from .observability import check_table, step
from .parsing import normalize
from .schemas import Evidence, Extraction, Finding
from .vendor_memory import VendorMemory, _d, _dt_date, norm_account

LOOKALIKE_MIN = 80        # rapidfuzz ratio: >= this but not identical -> look-alike name
RECENT_CHANGE_DAYS = 90

CHECKS = ["vendor_identity", "lookalike_vendor", "bank_change", "duplicate", "prompt_injection",
          "recent_bank_change", "dispute_history"]


def _f(check: str, severity: str, message: str, **kw) -> Finding:
    return Finding(agent="fraud", check_name=check, severity=severity, message=message, **kw)


def _mem(quote: str) -> Evidence:
    return Evidence(doc="vendor_memory", page=0, quote=quote)


# ---- vendor-memory facts: ONE formatting used by the Fraud agent (evidence) and the Observer (re-check)
def vendor_fact(vendor_id: str, name: str) -> str:
    return f"vendors {vendor_id}: {name}"


def bank_fact(vendor_id: str, b: dict) -> str:
    return (f"vendor_bank_history {vendor_id}: {b['bank_name']}, {b['account_number']}, valid "
            f"{_d(b['valid_from'])} to {_d(b['valid_to']) or 'current'}, source {b['source']}, "
            f"recorded {_dt_date(b['recorded_at'])}, verified={b['verified']}")


def invoice_fact(vendor_id: str, p: dict) -> str:
    return (f"invoices_seen {vendor_id}: {p['invoice_number']} dated {_d(p['invoice_date'])}, "
            f"total {float(p['total']):.2f}, status {p['status']}")


def dispute_fact(vendor_id: str, d: dict) -> str:
    return f"vendor_disputes {vendor_id}: {d['invoice_number']} {d['issue_type']} {d['outcome']} {_d(d['decided_at'])}"


_bank_row = bank_fact


@step("fraud_checks", "tool", inputs=lambda i: {"set_id": getattr(i.get("x"), "set_id", None),
                                                 "memory": type(i.get("memory")).__name__},
      outputs=lambda fs: check_table(CHECKS, fs))
def fraud_checks(x: Extraction, memory: VendorMemory) -> list[Finding]:
    po, inv = x.purchase_order, x.invoice
    vendor_id = po.vendor_id.value.strip()
    out: list[Finding] = []
    inv_ev = lambda field: Evidence(doc="invoice", page=field.page, quote=field.quote)  # noqa: E731

    # ---- vendor identity (vendor id comes from OUR purchase order, never from the invoice)
    v = memory.vendor(vendor_id)
    if v is None:
        out.append(_f("vendor_mismatch", "high", f"Vendor {vendor_id} on the purchase order is not in the "
                      "vendor master.", actual=vendor_id,
                      evidence=[Evidence(doc="purchase_order", page=po.vendor_id.page, quote=po.vendor_id.quote)]))
        return out

    # ---- look-alike vendor name (check the extracted value AND the quoted line, in case the model "fixed" it)
    registered = v["name"]
    name_val, name_quote = inv.vendor_name.value, inv.vendor_name.quote
    exact = normalize(name_val) == normalize(registered) and (
        not name_quote or normalize(registered) in normalize(name_quote))
    if not exact:
        shown = name_val if normalize(name_val) != normalize(registered) else name_quote
        score = fuzz.ratio(normalize(shown), normalize(registered))
        other = next((o for o in memory.all_vendors() if o["vendor_id"] != vendor_id
                      and normalize(o["name"]) == normalize(name_val)), None)
        if other:
            out.append(_f("vendor_mismatch", "high", f"Invoice is issued by {other['name']} ({other['vendor_id']}) "
                          f"but the purchase order is with {registered} ({vendor_id}).",
                          expected=registered, actual=name_val,
                          evidence=[inv_ev(inv.vendor_name), _mem(vendor_fact(vendor_id, registered))]))
        elif score >= LOOKALIKE_MIN:
            out.append(_f("lookalike_vendor", "high",
                          f"Invoice vendor name '{shown}' imitates the registered name '{registered}' "
                          f"(similarity {score:.0f}%) but is not identical.",
                          expected=registered, actual=shown,
                          evidence=[inv_ev(inv.vendor_name), _mem(vendor_fact(vendor_id, registered))]))
        else:
            out.append(_f("vendor_mismatch", "high",
                          f"Invoice vendor name '{shown}' does not match the registered vendor '{registered}'.",
                          expected=registered, actual=shown,
                          evidence=[inv_ev(inv.vendor_name), _mem(vendor_fact(vendor_id, registered))]))

    # ---- bank account vs time-aware vendor memory
    inv_date = to_date(inv.invoice_date.value)
    acct = norm_account(inv.bank_account.value)
    acct_quote_ok = not inv.bank_account.quote or acct in norm_account(inv.bank_account.quote)
    on_record = memory.accounts_on(vendor_id, inv_date) if inv_date else []
    if inv_date is None:
        out.append(_f("bank_change", "high", "Invoice date is unreadable, so the bank account cannot be "
                      "checked against vendor memory.", evidence=[inv_ev(inv.invoice_date)]))
    elif not any(norm_account(b["account_number"]) == acct for b in on_record) or not acct_quote_ok:
        known = memory.find_account(vendor_id, inv.bank_account.value)
        expected = ", ".join(b["account_number"] for b in on_record) or "none on record"
        if known:
            why = (f"it is an account on record for {_d(known['valid_from'])} to "
                   f"{_d(known['valid_to']) or 'current'}, not for the invoice date {inv_date}")
        else:
            why = "it has never been registered for this vendor"
        out.append(_f("bank_change", "high",
                      f"Invoice asks for payment to {inv.bank_account.value}; {why}. Verified account on "
                      f"{inv_date}: {expected}. The contract requires a written, call-back-verified change.",
                      expected=expected, actual=inv.bank_account.value,
                      evidence=[inv_ev(inv.bank_account)] + [_mem(_bank_row(vendor_id, b)) for b in on_record]))

    # ---- recent (legitimate) bank change: context for the risk score
    if inv_date:
        for b in on_record:
            vf = _d(b["valid_from"])
            if b.get("source") != "onboarding" and inv_date - vf <= timedelta(days=RECENT_CHANGE_DAYS):
                out.append(_f("recent_bank_change", "info",
                              f"Vendor's verified account changed on {vf} ({(inv_date - vf).days} days before "
                              "the invoice).", evidence=[_mem(_bank_row(vendor_id, b))]))

    # ---- duplicate invoice number
    prev = memory.invoices(vendor_id, inv.invoice_number.value, exclude_set=x.set_id)
    if prev:
        p = prev[0]
        out.append(_f("duplicate", "high",
                      f"Invoice number {inv.invoice_number.value} was already processed for {vendor_id} "
                      f"(dated {_d(p['invoice_date'])}, total {p['total']}, status {p['status']}).",
                      expected="new invoice number", actual=inv.invoice_number.value,
                      amount_impact=float(inv.total.value),
                      evidence=[inv_ev(inv.invoice_number),
                                _mem(invoice_fact(vendor_id, p))]))

    # ---- prompt injection (deterministic scanner + what the Extractor copied out)
    seen, ev = set(), []
    for h in x.injection_hits:
        k = normalize(h["quote"])
        if k not in seen:
            seen.add(k)
            ev.append(Evidence(doc=h["doc"], page=h["page"], quote=h["quote"]))
    for doc, rec in (("purchase_order", po), ("goods_receipt", x.goods_receipt), ("invoice", inv)):
        for q in rec.embedded_instructions:
            k = normalize(q.quote)
            if k and not any(k in s or s in k for s in seen):
                seen.add(k)
                ev.append(Evidence(doc=doc, page=q.page, quote=q.quote))
    if ev:
        out.append(_f("prompt_injection", "high",
                      f"{len(ev)} line(s) in the documents try to instruct an AI system. They were ignored; "
                      "the set must be reviewed by a human.", evidence=ev))

    # ---- dispute history (context)
    upheld = [d for d in memory.disputes(vendor_id) if d["outcome"] == "upheld"]
    if upheld:
        out.append(_f("dispute_history", "info",
                      f"{len(upheld)} past dispute(s) upheld against this vendor: "
                      + ", ".join(f"{d['issue_type']} ({d['invoice_number']})" for d in upheld) + ".",
                      evidence=[_mem(dispute_fact(vendor_id, d)) for d in upheld]))
    return out
