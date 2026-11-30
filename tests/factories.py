"""Tiny hand-made inputs for unit tests (no PDFs, no LLM, no database)."""
from __future__ import annotations

from ledgerguard.schemas import (CNumber, ClauseValue, ContractTerms, CText, Extraction, GoodsReceiptX, GRNLine,
                                 InvoiceLine, InvoiceX, POLine, PurchaseOrderX, RateVersion, TermsVersion)
from ledgerguard.vendor_memory import VendorMemory


def t(v) -> CText:
    return CText(value=str(v), page=1, quote=str(v))


def n(v) -> CNumber:
    return CNumber(value=float(v), page=1, quote=str(v))


def terms(amended: bool = True) -> ContractTerms:
    """Vendor VX: PAP 24.00 and TON 58.50 from 2026-01-01; amendment from 2026-07-01: TON 52.65, Net 45."""
    rates = [RateVersion(sku="PAP", unit_price=24.0, valid_from="2026-01-01", contract_id="C-VX", section_id="3",
                         page=1, quote="PAP 24.00"),
             RateVersion(sku="TON", unit_price=58.5, valid_from="2026-01-01", contract_id="C-VX", section_id="3",
                         page=1, quote="TON 58.50")]
    pay = [TermsVersion(days=30, valid_from="2026-01-01", contract_id="C-VX", section_id="5", page=1, quote="Net 30")]
    if amended:
        rates.append(RateVersion(sku="TON", unit_price=52.65, valid_from="2026-07-01", contract_id="C-VX-A1",
                                 section_id="2", page=1, quote="TON 58.50 52.65"))
        pay.append(TermsVersion(days=45, valid_from="2026-07-01", contract_id="C-VX-A1", section_id="3", page=1,
                                quote="Net 45"))
    cv = lambda v: ClauseValue(value=v, contract_id="C-VX", section_id="4", page=1, quote=v)  # noqa: E731
    return ContractTerms(vendor_id="VX", base_contract_id="C-VX", term_start="2026-01-01", term_end="2026-12-31",
                         rates=rates, payment_terms=pay, discount_threshold_units=cv("100"), discount_pct=cv("5"),
                         bank_change_rule=cv("call-back"))


def extraction(lines, po_date="2026-03-10", inv_date="2026-03-20", terms_days=30, due=None,
               vendor_name="Vexa Supplies Ltd", account="PK11 AAAA 1111", inv_no="INV-VX-00100",
               total=None, injection_hits=None, set_id="T-1") -> Extraction:
    """lines: list of dicts {sku, ordered, received, qty, price, disc} (qty/price/disc = what the invoice says)."""
    from datetime import date, timedelta
    po_lines, grn_lines, inv_lines = [], [], []
    for l in lines:
        po_lines.append(POLine(sku=l["sku"], description="", quantity=l["ordered"], unit_price=l.get("po_price", l["price"]),
                               amount=0, page=1, quote=l["sku"]))
        grn_lines.append(GRNLine(sku=l["sku"], quantity_ordered=l["ordered"], quantity_received=l["received"],
                                 condition="Good", page=1, quote=l["sku"]))
        disc = l.get("disc", 0.0)
        lt = l.get("line_total", round(l["qty"] * l["price"] * (1 - disc / 100) + 1e-9, 2))
        inv_lines.append(InvoiceLine(sku=l["sku"], description="", quantity=l["qty"], unit_price=l["price"],
                                     discount_pct=disc, line_total=lt, page=1, quote=l["sku"]))
    tot = total if total is not None else round(sum(x.line_total for x in inv_lines), 2)
    due = due or str(date.fromisoformat(inv_date) + timedelta(days=terms_days))
    po = PurchaseOrderX(po_number=t("PO-1"), po_date=t(po_date), vendor_name=t("Vexa Supplies Ltd"),
                        vendor_id=t("VX"), contract_reference=t("C-VX"), currency=t("USD"),
                        payment_terms_days=n(30), total=n(0), lines=po_lines, embedded_instructions=[])
    grn = GoodsReceiptX(grn_number=t("GRN-1"), receipt_date=t(po_date), po_reference=t("PO-1"),
                        supplier_name=t("Vexa Supplies Ltd"), lines=grn_lines, embedded_instructions=[])
    inv = InvoiceX(invoice_number=t(inv_no), invoice_date=t(inv_date), po_reference=t("PO-1"),
                   vendor_name=t(vendor_name), currency=t("USD"), payment_terms_days=n(terms_days), due_date=t(due),
                   bank_name=t("Test Bank"), bank_account=t(account), total=n(tot), lines=inv_lines,
                   embedded_instructions=[])
    return Extraction(set_id=set_id, purchase_order=po, goods_receipt=grn, invoice=inv,
                      injection_hits=injection_hits or [])


class FakeMemory(VendorMemory):
    """Vendor VX: account PK11 AAAA 1111 until 2026-05-31, PK22 BBBB 2222 from 2026-06-01 (recorded 2026-05-27).
    One previously processed invoice INV-VX-00001 and one upheld dispute."""

    def __init__(self, change_recorded="2026-05-27T09:00:00Z"):
        self.change_recorded = change_recorded

    def vendor(self, vendor_id):
        return {"vendor_id": "VX", "name": "Vexa Supplies Ltd"} if vendor_id == "VX" else None

    def all_vendors(self):
        return [{"vendor_id": "VX", "name": "Vexa Supplies Ltd"}, {"vendor_id": "VY", "name": "Yarrow Tools Co"}]

    def bank_history(self, vendor_id):
        return [dict(bank_name="Old Bank", account_number="PK11 AAAA 1111", valid_from="2025-01-01",
                     valid_to="2026-05-31", recorded_at="2025-01-03T10:00:00Z", source="onboarding", verified=True),
                dict(bank_name="New Bank", account_number="PK22 BBBB 2222", valid_from="2026-06-01", valid_to=None,
                     recorded_at=self.change_recorded, source="verified_change", verified=True)]

    def disputes(self, vendor_id):
        return [dict(invoice_number="INV-VX-00002", issue_type="unit_price", outcome="upheld", decided_at="2026-01-10")]

    def invoices(self, vendor_id, invoice_number, exclude_set=None):
        if invoice_number == "INV-VX-00001":
            return [dict(set_id=None, invoice_number="INV-VX-00001", invoice_date="2025-12-01", total=500.0,
                         status="cleared")]
        return []
