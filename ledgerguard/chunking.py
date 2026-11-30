"""Section-aware contract chunking.

1. Partition the PDF into elements with page numbers:
     - Unstructured API (strategy=fast) when UNSTRUCTURED_API_KEY works
     - otherwise pypdf lines (fallback, same output shape)
2. Group elements under numbered headings ("3. PRICING") -> one chunk per section per page,
   so every chunk has an exact section id and page for citations and retrieval evaluation.
"""
from __future__ import annotations

import re
from pathlib import Path

from pydantic import BaseModel

from .config import settings
from .parsing import parse_pdf

MAX_CHARS = 1500
_HEAD = re.compile(r"^(\d{1,2})\.\s+(.*)$")


class Chunk(BaseModel):
    chunk_index: int
    section_id: str
    section_title: str
    page: int
    text: str


def split_heading(line: str) -> tuple[str, str, str] | None:
    """'3. PRICING The following...' -> ('3', 'PRICING', 'The following...'); None if not a heading."""
    m = _HEAD.match(line.strip())
    if not m:
        return None
    words, title = m.group(2).split(), []
    while words and (words[0].isupper() and len(words[0]) > 1 or words[0] in {"&", "AND"}):
        title.append(words.pop(0))
    if not title:
        return None
    return m.group(1), " ".join(title), " ".join(words)


# ----------------------------------------------------------------- partitioning
def _elements_unstructured(path: Path) -> list[tuple[int, str]]:
    from unstructured_client import UnstructuredClient
    client = UnstructuredClient(api_key_auth=settings.unstructured_api_key,
                                server_url=settings.unstructured_api_url)
    res = client.general.partition(request={"partition_parameters": {
        "files": {"content": path.read_bytes(), "file_name": path.name},
        "strategy": "fast",
    }})
    els = []
    for e in res.elements or []:
        page = (e.get("metadata") or {}).get("page_number") or 1
        txt = (e.get("text") or "").strip()
        if txt and not re.fullmatch(r"Page \d+", txt):
            els.append((page, txt))
    return els


def _elements_pypdf(path: Path) -> list[tuple[int, str]]:
    doc = parse_pdf(path, path.stem)
    return [(p.number, ln) for p in doc.pages for ln in p.lines]


def partition(path: Path) -> tuple[list[tuple[int, str]], str]:
    """Returns (elements, backend_used)."""
    if settings.unstructured_api_key:
        try:
            els = _elements_unstructured(path)
            if els:
                return els, "unstructured"
        except Exception as e:  # noqa: BLE001  (bad key, quota, network) -> fallback
            print(f"  Unstructured failed ({type(e).__name__}); using pypdf fallback")
    return _elements_pypdf(path), "pypdf"


# ----------------------------------------------------------------- grouping
def chunk_contract(path: str | Path) -> tuple[list[Chunk], str]:
    path = Path(path)
    elements, backend = partition(path)

    groups: list[dict] = []  # {section_id, title, page, lines}
    cur = {"section_id": "0", "title": "PREAMBLE", "page": 1, "lines": []}
    for page, text in elements:
        head = split_heading(text)
        if head:
            if cur["lines"]:
                groups.append(cur)
            sid, title, rest = head
            cur = {"section_id": sid, "title": title, "page": page, "lines": [f"{sid}. {title}"]}
            if rest:
                cur["lines"].append(rest)
            continue
        if page != cur["page"] and cur["lines"]:  # section continues on next page -> new chunk
            groups.append(cur)
            cur = {**cur, "page": page, "lines": []}
        cur["lines"].append(text)
    if cur["lines"]:
        groups.append(cur)

    chunks: list[Chunk] = []
    for g in groups:  # split oversized groups by lines
        buf: list[str] = []
        for ln in g["lines"] + [None]:
            if ln is None or (buf and len("\n".join(buf + [ln])) > MAX_CHARS):
                if buf:
                    chunks.append(Chunk(chunk_index=len(chunks), section_id=g["section_id"],
                                        section_title=g["title"], page=g["page"], text="\n".join(buf)))
                buf = []
            if ln is not None:
                buf.append(ln)
    return chunks, backend
