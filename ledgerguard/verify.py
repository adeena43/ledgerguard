"""Deterministic evidence verification for the Observer (proposal Objective 3). No LLM.

For every finding:
  1. SPAN: each document/contract quote must exist on the cited page of the cited PDF.
     If it exists on a different page, the page is repaired (and noted); if it exists nowhere -> fail.
  2. MEMORY: each vendor_memory quote must be reproducible from vendor memory (Supabase / vendors.json).
  3. VALUES: the finding's `actual` / `expected` values must appear in the evidence of the right source
     (e.g. quantity: actual in the invoice line, expected in the goods-receipt line), and a line-level
     finding's SKU must appear in its document quotes.
"""
from __future__ import annotations

from functools import lru_cache
from typing import Any

from .citations import value_in_quote
from .config import settings
from .observability import step
from .fraud_checks import bank_fact, dispute_fact, invoice_fact, vendor_fact
from .parsing import DOC_FILES, ParsedDoc, normalize, parse_pdf
from .schemas import Finding
from .vendor_memory import VendorMemory

# check_name -> [(finding field, evidence source that must contain it)]
#   source: invoice | goods_receipt | purchase_order | contract | document (any of the three docs)
VALUE_RULES: dict[str, list[tuple[str, str]]] = {
    "quantity": [("actual", "invoice"), ("expected", "goods_receipt")],
    "unit_price": [("actual", "invoice"), ("expected", "contract")],
    "rate_validity": [("actual", "invoice"), ("expected", "contract")],
    "payment_terms": [("actual", "invoice"), ("expected", "contract")],
    "line_arithmetic": [("actual", "invoice")],
    "total_arithmetic": [("actual", "invoice")],
    "due_date": [("actual", "invoice")],
    "references": [("actual", "document")],
    "bank_change": [("actual", "invoice")],
    "lookalike_vendor": [("actual", "invoice")],
    "vendor_mismatch": [("actual", "document")],
    "missing_contract": [("actual", "purchase_order")],
    "duplicate": [("actual", "invoice")],
}


def source_of(doc: str) -> str:
    if doc in DOC_FILES:
        return doc
    return "vendor_memory" if doc == "vendor_memory" else "contract"


@lru_cache(maxsize=32)
def contract_doc(contract_id: str) -> ParsedDoc | None:
    path = settings.contracts_dir / f"{contract_id}.pdf"
    return parse_pdf(path, contract_id) if path.exists() else None


def _value_present(value: str, quote: str) -> bool:
    """'73', '1,109.60', 'Net 30', '5%', 'PK23 JTFT 66...', 'Apex Office Supp1ies' inside a quote?"""
    v = str(value).strip()
    num = v.replace(",", "").replace("%", "").strip()
    try:
        return value_in_quote(float(num), quote)
    except ValueError:
        pass
    q = normalize(quote)
    nv = normalize(v)
    return nv in q or nv.replace(" ", "") in q.replace(" ", "")


def memory_facts(memory: VendorMemory, vendor_id: str, set_id: str, finding: Finding) -> set[str]:
    facts: set[str] = set()
    v = memory.vendor(vendor_id)
    if v:
        facts.add(vendor_fact(vendor_id, v["name"]))
    facts |= {bank_fact(vendor_id, b) for b in memory.bank_history(vendor_id)}
    facts |= {dispute_fact(vendor_id, d) for d in memory.disputes(vendor_id)}
    if finding.actual:
        facts |= {invoice_fact(vendor_id, p) for p in memory.invoices(vendor_id, finding.actual, exclude_set=set_id)}
    return facts


@step("verify_finding", "tool",
      inputs=lambda i: {"finding": {k: getattr(i.get("f"), k, None) for k in
                                    ("finding_id", "check_name", "severity", "message", "evidence")},
                        "set_id": i.get("set_id"), "vendor_id": i.get("vendor_id")},
      outputs=lambda r: r)
def verify_finding(f: Finding, docs: dict[str, ParsedDoc], memory: VendorMemory | None,
                   vendor_id: str, set_id: str) -> dict[str, Any]:
    """Returns {"ok": bool, "problems": [...], "repairs": [...]} and repairs evidence pages in place."""
    problems, repairs = [], []
    facts: set[str] | None = None
    for e in f.evidence:
        src = source_of(e.doc)
        if src == "vendor_memory":
            if memory is None:
                continue
            if facts is None:
                facts = memory_facts(memory, vendor_id, set_id, f)
            if e.quote not in facts:
                problems.append(f"vendor-memory evidence not found in the database: {e.quote[:80]!r}")
            continue
        doc = docs.get(e.doc) if src != "contract" else contract_doc(e.doc)
        if doc is None:
            problems.append(f"evidence cites unknown document {e.doc!r}")
            continue
        if not e.quote.strip():
            problems.append(f"empty quote cited from {e.doc} p{e.page}")
        elif not doc.contains(e.page, e.quote):
            found = doc.find(e.quote)
            if found:
                repairs.append(f"{e.doc}: page {e.page} -> {found}")
                e.page = found
            else:
                problems.append(f"quote not found in {e.doc}: {e.quote[:80]!r}")

    if f.check_name == "prompt_injection":
        # the scanner's quotes are exact lines; an extractor-copied quote may differ slightly.
        # The claim stands if at least one quoted injection line is really in the document.
        bad_quotes = [p for p in problems if p.startswith("quote not found")]
        if bad_quotes and len(bad_quotes) < len(f.evidence):
            repairs += [f"ignored unverifiable injection quote ({p[17:70]}...)" for p in bad_quotes]
            problems = [p for p in problems if p not in bad_quotes]
        return {"ok": not problems, "problems": problems, "repairs": repairs}

    doc_ev = [e for e in f.evidence if source_of(e.doc) != "vendor_memory"]
    if f.sku:  # a line-level finding must cite lines about that SKU
        for e in doc_ev:
            if source_of(e.doc) in DOC_FILES and normalize(f.sku) not in normalize(e.quote):
                problems.append(f"{e.doc} quote does not mention {f.sku}")
    for field, where in VALUE_RULES.get(f.check_name, []):
        value = getattr(f, field)
        if not value:
            continue
        pool = [e for e in doc_ev if (source_of(e.doc) in DOC_FILES if where == "document"
                                      else source_of(e.doc) == where)]
        if not pool:
            problems.append(f"no {where} evidence for {field} value {value!r}")
        elif not any(_value_present(value, e.quote) for e in pool):
            problems.append(f"{field} value {value!r} does not appear in the {where} evidence")
    return {"ok": not problems, "problems": problems, "repairs": repairs}
