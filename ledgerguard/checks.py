"""Deterministic reconciliation checks (proposal Objective 4: "keep deterministic work deterministic").

Pure Python: no LLM, no database, no network. Input = Extractor output + Contract agent output.
Every rule here mirrors the business rules in the contract text (and in synth.py, which seeds them):

  * the contract version that applies is chosen by the PURCHASE ORDER date (amendments apply from their
    effective date; "purchase orders dated before this date keep the original prices")
  * an invoice may only bill goods actually received (goods receipt note)
  * volume discount applies to any invoice line whose invoiced quantity >= threshold
  * invoice payment terms must equal the contract terms
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any

from .observability import check_table, step
from .schemas import ContractTerms, Evidence, Extraction, Finding, RateVersion, TermsVersion

PRICE_TOL = 0.005   # unit prices are printed with 2 decimals
MONEY_TOL = 0.02    # rounding tolerance for line totals / invoice total
PCT_TOL = 0.01

CHECKS = [
    "references", "contract_term", "unordered_item", "quantity", "unit_price", "rate_validity",
    "volume_discount", "line_arithmetic", "total_arithmetic", "payment_terms", "due_date",
]


# ------------------------------------------------------------------ small helpers
def to_date(s: Any) -> date | None:
    try:
        return date.fromisoformat(str(s).strip()[:10])
    except (TypeError, ValueError):
        return None


def r2(x: float) -> float:
    return round(x + 1e-9, 2)


def money(x: float) -> str:
    return f"{x:,.2f}"


def _key(s: Any) -> str:
    return "".join(str(s).split()).upper()


def _num(s: Any) -> float | None:
    """'5', '5%', '5 percent', '100 units', '1,000' -> number (first number in the text)."""
    m = re.search(r"\d[\d,]*(?:\.\d+)?", str(s))
    return float(m.group(0).replace(",", "")) if m else None


def rates_for(terms: ContractTerms, sku: str) -> list[RateVersion]:
    """All price versions for one SKU, oldest first."""
    rs = [r for r in terms.rates if _key(r.sku) == _key(sku)]
    return sorted(rs, key=lambda r: to_date(r.valid_from) or date.min)


def rate_on(terms: ContractTerms, sku: str, d: date) -> RateVersion | None:
    """The price version in force on date d (latest valid_from <= d)."""
    valid = [r for r in rates_for(terms, sku) if (to_date(r.valid_from) or date.min) <= d]
    return valid[-1] if valid else None


def terms_on(terms: ContractTerms, d: date) -> TermsVersion | None:
    ts = sorted(terms.payment_terms, key=lambda t: to_date(t.valid_from) or date.min)
    valid = [t for t in ts if (to_date(t.valid_from) or date.min) <= d]
    return valid[-1] if valid else (ts[0] if ts else None)


def _ev(doc: str, page: int, quote: str) -> Evidence:
    return Evidence(doc=doc, page=page, quote=quote)


def _f(check: str, severity: str, message: str, **kw: Any) -> Finding:
    return Finding(agent="reconciler", check_name=check, severity=severity, message=message, **kw)


# ------------------------------------------------------------------ the checks
@step("reconcile_checks", "tool", inputs=lambda i: {"set_id": getattr(i.get("x"), "set_id", None),
                                                     "vendor_id": getattr(i.get("terms"), "vendor_id", None)},
      outputs=lambda fs: check_table(CHECKS, fs))
def reconcile(x: Extraction, terms: ContractTerms) -> list[Finding]:
    po, grn, inv = x.purchase_order, x.goods_receipt, x.invoice
    out: list[Finding] = []

    # ---- which date decides the contract version
    po_date = to_date(po.po_date.value)
    inv_date = to_date(inv.invoice_date.value)
    ref_date = po_date or inv_date
    if ref_date is None:
        out.append(_f("references", "high", "PO date and invoice date are unreadable; contract version "
                      "cannot be determined.", evidence=[_ev("purchase_order", po.po_date.page, po.po_date.quote)]))
        return out

    # ---- 1. references: invoice and GRN must point to this PO
    for doc, field in (("invoice", inv.po_reference), ("goods_receipt", grn.po_reference)):
        if _key(field.value) != _key(po.po_number.value):
            out.append(_f("references", "medium",
                          f"The {doc.replace('_', ' ')} references PO {field.value}, not {po.po_number.value}.",
                          expected=po.po_number.value, actual=field.value,
                          evidence=[_ev(doc, field.page, field.quote),
                                    _ev("purchase_order", po.po_number.page, po.po_number.quote)]))

    # ---- 2. contract term
    start, end = to_date(terms.term_start), to_date(terms.term_end)
    if start and end and not (start <= ref_date <= end):
        out.append(_f("contract_term", "high",
                      f"PO date {ref_date} is outside the contract term {start} to {end}.",
                      expected=f"{start}..{end}", actual=str(ref_date),
                      evidence=[_ev("purchase_order", po.po_date.page, po.po_date.quote)]))

    # ---- discount clause
    thr = _num(terms.discount_threshold_units.value)
    pct = _num(terms.discount_pct.value)
    disc_ev = _ev(terms.discount_pct.contract_id, terms.discount_pct.page, terms.discount_pct.quote)

    po_lines = {_key(l.sku): l for l in po.lines}
    grn_lines = {_key(l.sku): l for l in grn.lines}

    # ---- 3. line checks
    for ln in inv.lines:
        sku = ln.sku.strip()
        inv_ev = _ev("invoice", ln.page, ln.quote)
        pol, grl = po_lines.get(_key(sku)), grn_lines.get(_key(sku))
        rate = rate_on(terms, sku, ref_date)

        if pol is None:
            out.append(_f("unordered_item", "high", f"{sku} is invoiced but is not on purchase order "
                          f"{po.po_number.value}.", sku=sku, evidence=[inv_ev],
                          amount_impact=r2(ln.line_total)))

        # quantity: may only bill goods actually received
        received = grl.quantity_received if grl else 0
        if ln.quantity > received:
            price = ln.unit_price * (1 - ln.discount_pct / 100)
            ev = [inv_ev] + ([_ev("goods_receipt", grl.page, grl.quote)] if grl else [])
            out.append(_f("quantity", "high",
                          f"{sku}: invoiced quantity {ln.quantity} exceeds quantity received {received} "
                          f"(goods receipt {grn.grn_number.value}).",
                          sku=sku, expected=str(received), actual=str(ln.quantity),
                          amount_impact=r2((ln.quantity - received) * price), evidence=ev))

        # price: invoice unit price vs contract price on the PO date
        if rate is None:
            out.append(_f("unit_price", "medium", f"{sku} has no contract price in {terms.base_contract_id} "
                          f"on {ref_date}.", sku=sku, actual=money(ln.unit_price), evidence=[inv_ev]))
        elif abs(ln.unit_price - rate.unit_price) > PRICE_TOL:
            rate_ev = _ev(rate.contract_id, rate.page, rate.quote)
            impact = r2((ln.unit_price - rate.unit_price) * ln.quantity * (1 - ln.discount_pct / 100))
            older = [r for r in rates_for(terms, sku)
                     if (to_date(r.valid_from) or date.min) < (to_date(rate.valid_from) or date.min)
                     and abs(r.unit_price - ln.unit_price) <= PRICE_TOL]
            if older:  # billed at a price that was superseded by an amendment
                old = older[-1]
                out.append(_f("rate_validity", "high",
                              f"{sku}: invoiced at {money(ln.unit_price)}, the superseded price from "
                              f"{old.contract_id}. Since {rate.valid_from} the price is {money(rate.unit_price)} "
                              f"({rate.contract_id}); PO date is {ref_date}.",
                              sku=sku, expected=money(rate.unit_price), actual=money(ln.unit_price),
                              amount_impact=impact,
                              evidence=[inv_ev, rate_ev, _ev(old.contract_id, old.page, old.quote)]))
            else:
                over = ln.unit_price > rate.unit_price
                out.append(_f("unit_price", "high" if over else "low",
                              f"{sku}: invoiced unit price {money(ln.unit_price)} "
                              f"{'exceeds' if over else 'is below'} the contract price {money(rate.unit_price)} "
                              f"({rate.contract_id}, valid from {rate.valid_from}).",
                              sku=sku, expected=money(rate.unit_price), actual=money(ln.unit_price),
                              amount_impact=impact, evidence=[inv_ev, rate_ev]))

        # volume discount on the invoiced quantity
        if thr is not None and pct is not None:
            expected_pct = pct if ln.quantity >= thr else 0.0
            if ln.discount_pct + PCT_TOL < expected_pct:
                out.append(_f("volume_discount", "medium",
                              f"{sku}: {ln.quantity} units qualifies for the {pct:g}% volume discount "
                              f"(threshold {thr:g}), but the invoice applies {ln.discount_pct:g}%.",
                              sku=sku, expected=f"{expected_pct:g}%", actual=f"{ln.discount_pct:g}%",
                              amount_impact=r2(ln.quantity * ln.unit_price * (expected_pct - ln.discount_pct) / 100),
                              evidence=[inv_ev, disc_ev]))
            elif ln.discount_pct > expected_pct + PCT_TOL:
                out.append(_f("volume_discount", "info",
                              f"{sku}: invoice gives {ln.discount_pct:g}% discount although {ln.quantity} units "
                              f"is below the threshold {thr:g} (in the buyer's favour).",
                              sku=sku, expected=f"{expected_pct:g}%", actual=f"{ln.discount_pct:g}%",
                              evidence=[inv_ev, disc_ev]))

        # arithmetic: line total = qty x price x (1 - discount)
        calc = r2(ln.quantity * ln.unit_price * (1 - ln.discount_pct / 100))
        if abs(calc - ln.line_total) > MONEY_TOL:
            out.append(_f("line_arithmetic", "medium",
                          f"{sku}: line total {money(ln.line_total)} does not equal {ln.quantity} x "
                          f"{money(ln.unit_price)} less {ln.discount_pct:g}% = {money(calc)}.",
                          sku=sku, expected=money(calc), actual=money(ln.line_total),
                          amount_impact=r2(ln.line_total - calc), evidence=[inv_ev]))

    # ---- 4. invoice total = sum of line totals
    s = r2(sum(l.line_total for l in inv.lines))
    if abs(s - inv.total.value) > MONEY_TOL:
        out.append(_f("total_arithmetic", "medium",
                      f"Invoice total {money(inv.total.value)} does not equal the sum of the lines {money(s)}.",
                      expected=money(s), actual=money(inv.total.value), amount_impact=r2(inv.total.value - s),
                      evidence=[_ev("invoice", inv.total.page, inv.total.quote)]))

    # ---- 5. payment terms (contract version on the PO date)
    t = terms_on(terms, ref_date)
    inv_days = int(round(inv.payment_terms_days.value))
    if t and inv_days != t.days:
        out.append(_f("payment_terms", "medium",
                      f"Invoice states Net {inv_days}; the contract requires Net {t.days} "
                      f"({t.contract_id}, valid from {t.valid_from}).",
                      expected=f"Net {t.days}", actual=f"Net {inv_days}",
                      evidence=[_ev("invoice", inv.payment_terms_days.page, inv.payment_terms_days.quote),
                                _ev(t.contract_id, t.page, t.quote)]))

    # ---- 6. due date = invoice date + stated terms
    due = to_date(inv.due_date.value)
    if inv_date and due and due != inv_date + timedelta(days=inv_days):
        out.append(_f("due_date", "low",
                      f"Due date {due} does not equal invoice date {inv_date} + {inv_days} days.",
                      expected=str(inv_date + timedelta(days=inv_days)), actual=str(due),
                      evidence=[_ev("invoice", inv.due_date.page, inv.due_date.quote)]))
    return out
