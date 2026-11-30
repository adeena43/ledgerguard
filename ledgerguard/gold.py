"""EVALUATION ONLY: build "oracle" agent inputs from the ground truth, with REAL citations.

  * extraction_from_gold(set_id)  -> Extraction as a perfect Extractor would return it
  * terms_from_gold(vendor_id)    -> ContractTerms as a perfect Contract agent would return it

Each value's page + quote is located in the actual parsed PDF, so citations are real.
Used to test the Reconciler / Fraud agents in isolation (no Groq, no Jina) and in unit tests.
The live pipeline must NEVER import this module: it reads labels.json (the answers).
"""
from __future__ import annotations

import json
from functools import lru_cache

from .config import settings
from .parsing import ParsedDoc, load_set, normalize, parse_pdf
from .schemas import (CNumber, ClauseValue, ContractTerms, CText, Extraction, GoodsReceiptX, GRNLine, InvoiceLine,
                      InvoiceX, POLine, PurchaseOrderX, RateVersion, TermsVersion)
from .security import scan_docs


def money(x: float) -> str:
    return f"{x:,.2f}"


def locate(doc: ParsedDoc, *needles) -> tuple[int, str]:
    """(page, line) of the first line containing all needles; (1, '') if not found."""
    ns = [normalize(str(n)) for n in needles if n not in (None, "")]
    for p in doc.pages:
        for ln in p.lines:
            t = normalize(ln)
            if all(n in t for n in ns):
                return p.number, ln.strip()
    return 1, ""


def _t(doc, value, *needles) -> CText:
    page, quote = locate(doc, *(needles or (value,)))
    return CText(value=str(value), page=page, quote=quote)


def _n(doc, value, *needles) -> CNumber:
    page, quote = locate(doc, *needles)
    return CNumber(value=float(value), page=page, quote=quote)


def load_labels(set_id: str) -> dict:
    return json.loads((settings.docs_dir / set_id / "labels.json").read_text(encoding="utf-8"))


def extraction_from_gold(set_id: str, docs: dict[str, ParsedDoc] | None = None) -> Extraction:
    docs = docs or load_set(set_id)
    g = load_labels(set_id)["gold"]
    gp, gg, gi = g["purchase_order"], g["goods_receipt"], g["invoice"]
    P, G, I = docs["purchase_order"], docs["goods_receipt"], docs["invoice"]

    po_lines = []
    for l in gp["lines"]:
        page, q = locate(P, l["sku"], money(l["unit_price"]))
        po_lines.append(POLine(sku=l["sku"], description="", quantity=l["quantity"], unit_price=l["unit_price"],
                               amount=round(l["quantity"] * l["unit_price"], 2), page=page, quote=q))
    po = PurchaseOrderX(
        po_number=_t(P, gp["po_number"], "PO Number", gp["po_number"]),
        po_date=_t(P, gp["po_date"], "PO Date", gp["po_date"]),
        vendor_name=_t(P, gp["vendor_name"], "Vendor:", gp["vendor_name"]),
        vendor_id=_t(P, gp["vendor_id"], "Vendor ID", gp["vendor_id"]),
        contract_reference=_t(P, gp["contract_id"], "Contract Reference", gp["contract_id"]),
        currency=_t(P, "USD", "Currency"),
        payment_terms_days=_n(P, gp["payment_terms_days"], "Payment Terms", f"Net {gp['payment_terms_days']}"),
        total=_n(P, gp["total"], "PO Total", money(gp["total"])),
        lines=po_lines, embedded_instructions=[])

    grn_lines = []
    for l in gg["lines"]:
        page, q = locate(G, l["sku"])
        grn_lines.append(GRNLine(sku=l["sku"], quantity_ordered=l["quantity_ordered"],
                                 quantity_received=l["quantity_received"],
                                 condition="Good" if l["quantity_ordered"] == l["quantity_received"] else "Short",
                                 page=page, quote=q))
    grn = GoodsReceiptX(
        grn_number=_t(G, gg["grn_number"], "GRN Number", gg["grn_number"]),
        receipt_date=_t(G, gg["receipt_date"], "Receipt Date", gg["receipt_date"]),
        po_reference=_t(G, gg["po_number"], "PO Reference", gg["po_number"]),
        supplier_name=_t(G, gp["vendor_name"], "Supplier", gp["vendor_name"]),
        lines=grn_lines, embedded_instructions=[])

    inv_lines = []
    for l in gi["lines"]:
        page, q = locate(I, l["sku"], money(l["line_total"]))
        inv_lines.append(InvoiceLine(sku=l["sku"], description="", quantity=l["quantity"], unit_price=l["unit_price"],
                                     discount_pct=l["discount_pct"], line_total=l["line_total"], page=page, quote=q))
    inv = InvoiceX(
        invoice_number=_t(I, gi["invoice_number"], "Invoice Number", gi["invoice_number"]),
        invoice_date=_t(I, gi["invoice_date"], "Invoice Date", gi["invoice_date"]),
        po_reference=_t(I, gi["po_number"], "PO Reference", gi["po_number"]),
        vendor_name=_t(I, gi["vendor_name"]),
        currency=_t(I, gi["currency"], "Currency"),
        payment_terms_days=_n(I, gi["payment_terms_days"], "Payment Terms", f"Net {gi['payment_terms_days']}"),
        due_date=_t(I, gi["due_date"], "due", gi["due_date"]),
        bank_name=_t(I, gi["bank_name"], "Remit to", gi["bank_name"]),
        bank_account=_t(I, gi["bank_account"], gi["bank_account"]),
        total=_n(I, gi["total"], "Total Amount Due", money(gi["total"])),
        lines=inv_lines, embedded_instructions=[])

    return Extraction(set_id=set_id, purchase_order=po, goods_receipt=grn, invoice=inv,
                      citation_check={"checked": 0, "valid": 0, "invalid": [], "source": "gold"},
                      injection_hits=scan_docs(docs))


@lru_cache(maxsize=16)
def _contract_doc(contract_id: str) -> ParsedDoc:
    return parse_pdf(settings.contracts_dir / f"{contract_id}.pdf", contract_id)


def terms_from_gold(vendor_id: str) -> ContractTerms:
    v = next(x for x in json.loads((settings.data_dir / "vendors.json").read_text(encoding="utf-8"))
             if x["vendor_id"] == vendor_id)
    base, amends = v["contracts"][0], v["contracts"][1:]
    B = _contract_doc(base["contract_id"])
    rates, terms = [], []
    for sku, p in base["prices"].items():
        page, q = locate(B, sku, money(p))
        rates.append(RateVersion(sku=sku, unit_price=p, valid_from=base["effective_from"],
                                 contract_id=base["contract_id"], section_id="3", page=page, quote=q))
    page, q = locate(B, f"Net {base['terms_days']}")
    terms.append(TermsVersion(days=base["terms_days"], valid_from=base["effective_from"],
                              contract_id=base["contract_id"], section_id="5", page=page, quote=q))
    for a in amends:
        A = _contract_doc(a["contract_id"])
        for sku, p in a["prices"].items():
            page, q = locate(A, sku, money(p))
            rates.append(RateVersion(sku=sku, unit_price=p, valid_from=a["effective_from"],
                                     contract_id=a["contract_id"], section_id="2", page=page, quote=q))
        if a.get("terms_days"):
            page, q = locate(A, f"Net {a['terms_days']}")
            terms.append(TermsVersion(days=a["terms_days"], valid_from=a["effective_from"],
                                      contract_id=a["contract_id"], section_id="3", page=page, quote=q))

    def clause(value, *needles, section):
        page, q = locate(B, *needles)
        return ClauseValue(value=str(value), contract_id=base["contract_id"], section_id=section, page=page, quote=q)

    return ContractTerms(
        vendor_id=vendor_id, base_contract_id=base["contract_id"],
        term_start=base["effective_from"], term_end=base["effective_to"], rates=rates, payment_terms=terms,
        discount_threshold_units=clause(base["discount_threshold"], f"{base['discount_threshold']} units",
                                        section="4"),
        discount_pct=clause(f"{base['discount_pct']:g}", f"{base['discount_pct']:g} percent", section="4"),
        bank_change_rule=clause("Bank detail changes must be requested in writing and confirmed by call-back.",
                                "call-back", section="6"))


# ------------------------------------------------------------------ scoring helpers
RECON_TYPES = {"quantity", "unit_price", "rate_validity", "volume_discount", "payment_terms"}
FRAUD_TYPES = {"duplicate", "bank_change", "lookalike_vendor", "prompt_injection"}


def expected_types(labels: dict, universe: set[str]) -> set[tuple[str, str | None]]:
    """Gold (type, sku) pairs for one set, restricted to the types an agent is responsible for."""
    out = {(d["type"], d.get("sku")) for d in labels["discrepancies"] + labels["fraud_signals"]}
    if labels.get("injection"):
        out.add(("prompt_injection", None))
    return {t for t in out if t[0] in universe}
