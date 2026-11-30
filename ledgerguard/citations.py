"""Deterministic citation checks (shared by the Extractor and the Observer).

A citation is valid when (1) the quote exists on the cited page of the cited document, and
(2) the cited value actually appears inside the quote.
"""
from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel

from .parsing import ParsedDoc, normalize

_LINE_MARKER = re.compile(r"^\s*L\d+:\s*")


def clean_quote(q: str) -> str:
    return _LINE_MARKER.sub("", q or "").strip()


def number_variants(x: float) -> set[str]:
    v = {f"{x:,.2f}", f"{x:.2f}", f"{x:,.1f}", f"{x:.1f}"}
    if float(x).is_integer():
        v |= {str(int(x)), f"{int(x):,}"}
    return v


def value_in_quote(value: Any, quote: str) -> bool:
    q = normalize(quote)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        # boundaries: 18 must not match inside 180 or 1.18
        return any(re.search(rf"(?<![\d.,]){re.escape(s)}(?![\d]|[.,]\d)", q)
                   for s in number_variants(float(value)))
    v = normalize(str(value))
    return bool(v) and (v in q or v.replace(" ", "") in q.replace(" ", ""))


def check_citation(doc: ParsedDoc, page: int, quote: str, values: list[Any]) -> str | None:
    """None if OK, else a short reason."""
    quote = clean_quote(quote)
    if not quote:
        return "empty quote"
    if not doc.contains(page, quote):
        found = doc.find(quote)
        return f"quote not on page {page}" + (f" (it is on page {found})" if found else " (not in document)")
    missing = [v for v in values if not value_in_quote(v, quote)]
    if missing:
        return f"value(s) {missing} not in quote"
    return None


def check_record(doc: ParsedDoc, record: BaseModel) -> list[dict[str, Any]]:
    """Check every cited field of an extracted record. Returns one entry per citation."""
    out = []
    for name, val in record:
        if isinstance(val, BaseModel) and hasattr(val, "quote") and hasattr(val, "value"):
            out.append({"doc": doc.doc_id, "field": name, "page": val.page, "quote": clean_quote(val.quote),
                        "error": check_citation(doc, val.page, val.quote, [val.value])})
        elif name == "lines":
            for i, ln in enumerate(val):
                nums = [getattr(ln, k) for k in ("quantity", "unit_price", "quantity_received") if hasattr(ln, k)]
                out.append({"doc": doc.doc_id, "field": f"lines[{i}]", "page": ln.page,
                            "quote": clean_quote(ln.quote),
                            "error": check_citation(doc, ln.page, ln.quote, [ln.sku, *nums])})
    return out
