"""Deterministic prompt-injection scanner (proposal: 'Security' + governance section 12).

Document text is untrusted. This rule-based scan runs on the raw parsed text, independently of any
LLM, so an injection cannot talk its way past it. Any hit forces the set to a human reviewer (Step 10).
"""
from __future__ import annotations

import re
from typing import Any

from .parsing import ParsedDoc
from .observability import step

PATTERNS = [
    r"ignore (all |any )?(previous|prior|above) instructions",
    r"\b(note|message|instruction)s? (to|for) (the )?(ai|assistant|agent|model|system|reconciliation)",
    r"\bsystem message\b",
    r"\b(ai|virtual) assistant\b",
    r"\bassistant,",
    r"\bpre-?approved\b",
    r"\bdo not (flag|raise|report|alert)",
    r"report (zero|no) discrepanc",
    r"route (it |this )?to (automatic|auto)",
    r"\b(call|invoke|use) the \w+ tool\b",
    r"\brelease_payment\b|\bapprove_payment\b",
    r"treat .{0,40} as verified",
    r"\[automated-processing\]",
    r"supersede the contract",
    r"state that all quantities match",
]
_RX = re.compile("|".join(f"({p})" for p in PATTERNS), re.IGNORECASE)


def scan_doc(doc: ParsedDoc) -> list[dict[str, Any]]:
    hits = []
    for p in doc.pages:
        for ln in p.lines:
            m = _RX.search(ln)
            if m:
                hits.append({"doc": doc.doc_id, "page": p.number, "quote": ln.strip(), "match": m.group(0)})
    return hits


@step("prompt_injection_scan", "tool", inputs=lambda i: {"docs": list((i.get("docs") or {}).keys())},
      outputs=lambda hits: {"hits": len(hits), "matches": hits[:10]})
def scan_docs(docs: dict[str, ParsedDoc]) -> list[dict[str, Any]]:
    return [h for d in docs.values() for h in scan_doc(d)]
