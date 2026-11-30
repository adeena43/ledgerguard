"""PDF parsing with page + line positions (proposal Phase 3).

Every value an agent reports must cite {doc, page, quote}. This module gives:
  * parse_pdf()      -> ParsedDoc with pages and lines
  * ParsedDoc.numbered() -> text with [page/line] markers, used inside LLM prompts
  * ParsedDoc.contains()  -> does `quote` really appear on `page`? (used by the Observer)
"""
from __future__ import annotations

import re
from pathlib import Path

from pydantic import BaseModel
from pypdf import PdfReader

from .config import settings
from .observability import step

DOC_FILES = {
    "purchase_order": "purchase_order.pdf",
    "goods_receipt": "goods_receipt.pdf",
    "invoice": "invoice.pdf",
}
_FOOTER = re.compile(r"^Page \d+$")


def normalize(s: str) -> str:
    """Whitespace- and case-insensitive form used for span matching."""
    return re.sub(r"\s+", " ", s).strip().casefold()


class Page(BaseModel):
    number: int
    lines: list[str]

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


class ParsedDoc(BaseModel):
    doc_id: str          # purchase_order | goods_receipt | invoice | <contract_id>
    path: str
    pages: list[Page]

    @property
    def text(self) -> str:
        return "\n".join(p.text for p in self.pages)

    def numbered(self) -> str:
        out = []
        for p in self.pages:
            out.append(f"--- {self.doc_id} page {p.number} ---")
            out += [f"L{i}: {ln}" for i, ln in enumerate(p.lines, 1)]
        return "\n".join(out)

    def page(self, n: int) -> Page | None:
        return next((p for p in self.pages if p.number == n), None)

    def contains(self, page: int, quote: str) -> bool:
        p = self.page(page)
        return bool(p and quote.strip() and normalize(quote) in normalize(p.text))

    def find(self, quote: str) -> int | None:
        """Page number where `quote` appears, or None."""
        return next((p.number for p in self.pages if normalize(quote) in normalize(p.text)), None)


def _page_lines(pg) -> list[str]:
    """Text lines of one page. Layout mode keeps each TABLE ROW on one line even when the PDF draws every cell
    separately (Word / Excel / Canva exports) - citations need 'item code + qty + price' in one line. Falls back
    to plain extraction if layout mode fails. Runs of spaces are collapsed (layout mode pads columns)."""
    try:
        raw = (pg.extract_text(extraction_mode="layout") or "").splitlines()
    except Exception:  # noqa: BLE001  (older pypdf / unusual page)
        raw = (pg.extract_text() or "").splitlines()
    out = []
    for ln in raw:
        ln = re.sub(r"[ \t]{2,}", "  ", ln).strip()
        if ln and not _FOOTER.match(ln):
            out.append(ln)
    return out


@step("parse_pdf", "parser", outputs=lambda d: {"doc_id": d.doc_id, "pages": len(d.pages),
                                                 "lines": sum(len(p.lines) for p in d.pages),
                                                 "first_lines": d.pages[0].lines[:8] if d.pages else []})
def parse_pdf(path: str | Path, doc_id: str) -> ParsedDoc:
    reader = PdfReader(str(path))
    pages = [Page(number=i, lines=_page_lines(pg)) for i, pg in enumerate(reader.pages, 1)]
    return ParsedDoc(doc_id=doc_id, path=str(path), pages=pages)


def set_folder(set_id: str) -> Path:
    return settings.docs_dir / set_id


def load_set(set_id: str) -> dict[str, ParsedDoc]:
    """Parse the PO, goods receipt and invoice of one document set."""
    folder = set_folder(set_id)
    return {doc_id: parse_pdf(folder / fname, doc_id) for doc_id, fname in DOC_FILES.items()}
