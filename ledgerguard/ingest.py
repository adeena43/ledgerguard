"""DOCUMENT INGESTION (used by the Streamlit UI; plain Python so it is testable and reusable by MCP).

Three things can be ingested:
  * a document set  - purchase order + goods receipt + invoice PDFs  -> data/docs/UPL-NNNN/ + document_sets row
  * a contract      - base contract or amendment PDF for a vendor     -> data/contracts/<id>.pdf + contracts row
                                                                         + chunks/embeddings (pgvector)
  * a vendor        - name + verified bank account                     -> vendors + vendor_bank_history

Uploaded files are untrusted:
  * they are stored under FIXED names (never the uploader's file name -> no path tricks),
  * only parsed as text with pypdf (nothing is executed),
  * scanned for prompt injection before any agent sees them (the agents treat them as data anyway),
  * fingerprinted with sha256 so a re-upload of the same file is flagged.
"""
from __future__ import annotations

import hashlib
import io
import json
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from pypdf import PdfReader

from .config import settings
from .parsing import DOC_FILES, parse_pdf
from .security import scan_doc

MAX_BYTES = 15 * 1024 * 1024
MIN_TEXT_CHARS = 40
SET_PREFIX = "UPL"
# words that identify each kind of document. A file that clearly looks like ANOTHER slot's document is refused
# (swapped uploads would make the agents read a goods note as a purchase order).
SIGNATURE_WORDS = {
    "purchase_order": ["purchase order", "po number", "po no", "order date", "po date", "order total", "po total"],
    "goods_receipt": ["goods receipt", "goods received", "grn number", "grn no", "date received", "receipt date",
                      "qty received", "quantity received", "against po"],
    "invoice": ["invoice no", "invoice number", "invoice date", "total due", "amount due", "remit to", "bill to"],
}
# words we expect on each kind of document (a warning, not an error, if missing)
EXPECTED_WORDS = {
    "purchase_order": ["purchase order", "po number", "po date"],
    "goods_receipt": ["goods receipt", "grn", "received"],
    "invoice": ["invoice"],
    "contract": ["agreement", "contract"],
    "amendment": ["amendment"],
}
DOC_LABELS = {"purchase_order": "Purchase order", "goods_receipt": "Goods receipt note", "invoice": "Invoice"}


@dataclass
class FileCheck:
    doc_type: str
    file_name: str
    ok: bool
    sha256: str = ""
    size_bytes: int = 0
    pages: int = 0
    chars: int = 0
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    injection_hits: list[dict] = field(default_factory=list)
    seen_before: list[dict] = field(default_factory=list)   # earlier uploads with the same sha256


@dataclass
class IngestResult:
    ok: bool
    set_id: str | None
    files: list[FileCheck]
    message: str = ""

    @property
    def warnings(self) -> list[str]:
        return [f"{DOC_LABELS.get(f.doc_type, f.doc_type)}: {w}" for f in self.files for w in f.warnings]


# ------------------------------------------------------------------ validation
def check_pdf(data: bytes, doc_type: str, file_name: str = "", lookup_seen: bool = True) -> FileCheck:
    """Validate one uploaded PDF. Never raises: problems are returned as errors / warnings."""
    fc = FileCheck(doc_type=doc_type, file_name=file_name, ok=False, size_bytes=len(data),
                   sha256=hashlib.sha256(data).hexdigest())
    if not data:
        fc.errors.append("empty file")
        return fc
    if len(data) > MAX_BYTES:
        fc.errors.append(f"file is {len(data) / 1e6:.1f} MB; the limit is {MAX_BYTES / 1e6:.0f} MB")
        return fc
    if not data.lstrip()[:5].startswith(b"%PDF"):
        fc.errors.append("not a PDF file")
        return fc
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            fc.errors.append("PDF is password-protected")
            return fc
        texts = [(p.extract_text() or "") for p in reader.pages]
    except Exception as e:  # noqa: BLE001  (corrupt PDF)
        fc.errors.append(f"could not read the PDF ({type(e).__name__})")
        return fc
    fc.pages, fc.chars = len(texts), sum(len(t.strip()) for t in texts)
    if fc.pages == 0:
        fc.errors.append("PDF has no pages")
        return fc
    if fc.chars < MIN_TEXT_CHARS:
        fc.errors.append("no text layer found (scanned image?). Only text PDFs are supported - OCR is not.")
        return fc
    low = " ".join(texts).lower()
    looks_like = classify(low)
    if doc_type in SIGNATURE_WORDS and looks_like and looks_like != doc_type:
        fc.errors.append(f"this file looks like a {DOC_LABELS[looks_like].lower()}, not a "
                         f"{DOC_LABELS[doc_type].lower()} - it is probably in the wrong upload slot")
        return fc
    words = EXPECTED_WORDS.get(doc_type, [])
    if words and not any(w in low for w in words):
        fc.warnings.append(f"does not look like a {DOC_LABELS.get(doc_type, doc_type).lower()} "
                           f"(none of {words} found) - check the upload slot")
    if lookup_seen:
        fc.seen_before = _seen(fc.sha256)
        for s in fc.seen_before[:3]:
            where = s.get("set_id") or s.get("contract_id")
            fc.warnings.append(f"this exact file was uploaded before ({where}, {str(s.get('uploaded_at'))[:16]})")
    fc.ok = True
    return fc


def classify(text: str) -> str | None:
    """Which document type the text clearly is (most signature words, with a margin of 2), else None."""
    low = text.lower()
    scores = {d: sum(w in low for w in ws) for d, ws in SIGNATURE_WORDS.items()}
    best = max(scores, key=scores.get)
    rest = max(v for d, v in scores.items() if d != best)
    return best if scores[best] >= 2 and scores[best] - rest >= 2 else None


def _seen(sha: str) -> list[dict]:
    try:
        from .db import fetch_all
        return fetch_all("select set_id, contract_id, doc_type, uploaded_at from uploaded_files "
                         "where sha256=%s order by uploaded_at desc", (sha,))
    except Exception:  # noqa: BLE001  (DB not migrated / offline): duplicate check is best-effort
        return []


# ------------------------------------------------------------------ document sets
def next_set_id(use_db: bool = True) -> str:
    """Next free UPL-NNNN id: after every folder in data/docs and (use_db) every id already in document_sets."""
    nums = [int(m.group(1)) for p in settings.docs_dir.glob(f"{SET_PREFIX}-*")
            if (m := re.fullmatch(rf"{SET_PREFIX}-(\d+)", p.name))]
    if use_db:
        try:
            from .db import fetch_all
            nums += [int(r["set_id"].split("-")[1]) for r in
                     fetch_all("select set_id from document_sets where set_id like %s", (f"{SET_PREFIX}-%",))]
        except Exception:  # noqa: BLE001
            pass
    return f"{SET_PREFIX}-{max(nums, default=0) + 1:04d}"


def ingest_set(files: dict[str, tuple[str, bytes]], uploaded_by: str = "ui", save_db: bool = True,
               set_id: str | None = None) -> IngestResult:
    """files: {doc_type: (original_file_name, pdf_bytes)} for purchase_order, goods_receipt, invoice.
    Validates all three first; writes nothing unless all three are valid."""
    missing = [d for d in DOC_FILES if d not in files]
    if missing:
        return IngestResult(False, None, [], f"missing: {', '.join(DOC_LABELS[m] for m in missing)}")
    checks = [check_pdf(data, d, name, lookup_seen=save_db) for d, (name, data) in files.items()]
    if not all(c.ok for c in checks):
        bad = "; ".join(f"{DOC_LABELS[c.doc_type]}: {', '.join(c.errors)}" for c in checks if not c.ok)
        return IngestResult(False, None, checks, f"not ingested - {bad}")

    set_id = set_id or next_set_id(use_db=save_db)
    folder = settings.docs_dir / set_id
    folder.mkdir(parents=True, exist_ok=False)
    for c in checks:
        (folder / DOC_FILES[c.doc_type]).write_bytes(files[c.doc_type][1])
        c.injection_hits = scan_doc(parse_pdf(folder / DOC_FILES[c.doc_type], c.doc_type))
        if c.injection_hits:
            c.warnings.append(f"{len(c.injection_hits)} line(s) look like instructions to an AI "
                              "(possible prompt injection) - the audit will escalate this set")

    meta = {"uploaded_by": uploaded_by, "uploaded_at": date.today().isoformat(),
            "files": {c.doc_type: {"name": c.file_name, "sha256": c.sha256, "pages": c.pages} for c in checks},
            "injection_prescan": sum(len(c.injection_hits) for c in checks)}
    if save_db:
        from .audit import log_event
        from .db import get_conn
        with get_conn() as conn:
            conn.execute("insert into document_sets (set_id, split, folder, labels, source, meta) "
                         "values (%s, 'uploaded', %s, '{}'::jsonb, 'uploaded', %s::jsonb)",
                         (set_id, f"docs/{set_id}", json.dumps(meta)))
            for c in checks:
                conn.execute("insert into uploaded_files (set_id, doc_type, file_name, sha256, size_bytes, pages, "
                             "chars, uploaded_by) values (%s,%s,%s,%s,%s,%s,%s,%s)",
                             (set_id, c.doc_type, c.file_name, c.sha256, c.size_bytes, c.pages, c.chars, uploaded_by))
        log_event("ui", "documents_ingested", meta, set_id=set_id)
    return IngestResult(True, set_id, checks, f"ingested as {set_id}")


def attach_vendor(set_id: str, vendor_id: str) -> None:
    """After an audit identifies (or the user picks) the vendor, link the set to it."""
    from .db import execute
    execute("update document_sets set vendor_id=%s where set_id=%s and exists "
            "(select 1 from vendors where vendor_id=%s)", (vendor_id, set_id, vendor_id))


# ------------------------------------------------------------------ contracts
def suggest_contract_id(vendor_id: str, doc_type: str, parent: str | None, effective_from: date) -> str:
    if doc_type == "contract":
        return f"C-{vendor_id}-{effective_from.year}"
    from .db import fetch_one
    n = fetch_one("select count(*) as n from contracts where parent_contract_id=%s", (parent,))["n"]
    return f"{parent}-A{n + 1}"


def index_contract(contract: dict[str, Any]) -> dict[str, Any]:
    """Chunk + embed + store one contract (same logic as scripts.index_contracts, for a single file)."""
    from .chunking import chunk_contract
    from .db import get_conn, to_vector
    from .embeddings import embed
    from .retrieval import embedding_text
    chunks, backend = chunk_contract(settings.data_dir / contract["file_path"])
    if not chunks:
        raise ValueError("no sections found in the contract text")
    vectors = embed([embedding_text(contract, ch.model_dump()) for ch in chunks])
    with get_conn() as conn:
        conn.execute("delete from contract_chunks where contract_id=%s", (contract["contract_id"],))
        for ch, vec in zip(chunks, vectors):
            conn.execute(
                "insert into contract_chunks (contract_id, vendor_id, chunk_index, section_id, section_title, page, "
                "text, embedding) values (%s,%s,%s,%s,%s,%s,%s,%s::vector)",
                (contract["contract_id"], contract["vendor_id"], ch.chunk_index, ch.section_id, ch.section_title,
                 ch.page, ch.text, to_vector(vec)))
    sections = sorted({ch.section_id for ch in chunks}, key=lambda s: int(s) if s.isdigit() else 999)
    return {"chunks": len(chunks), "sections": sections, "backend": backend}


def invalidate_terms_cache(vendor_id: str) -> int:
    """Contract terms are cached per vendor; a new contract/amendment must force the Contract agent to re-read."""
    n = 0
    for p in (settings.data_dir / "cache" / "contract_terms").glob(f"{vendor_id}__*.json"):
        p.unlink()
        n += 1
    return n


def ingest_contract(vendor_id: str, doc_type: str, file_name: str, data: bytes, effective_from: date,
                    effective_to: date | None, title: str = "", parent_contract_id: str | None = None,
                    contract_id: str | None = None, uploaded_by: str = "ui") -> dict[str, Any]:
    """Validate, store, register and index a contract or amendment. Returns a summary dict (raises ValueError)."""
    from .audit import log_event
    from .db import execute, fetch_one
    if doc_type not in ("contract", "amendment"):
        raise ValueError("doc_type must be 'contract' or 'amendment'")
    if not fetch_one("select 1 as x from vendors where vendor_id=%s", (vendor_id,)):
        raise ValueError(f"unknown vendor {vendor_id} - register the vendor first")
    if doc_type == "amendment":
        if not parent_contract_id or not fetch_one(
                "select 1 as x from contracts where contract_id=%s and vendor_id=%s", (parent_contract_id, vendor_id)):
            raise ValueError("an amendment needs its base contract (parent) for the same vendor")
    if effective_to and effective_to < effective_from:
        raise ValueError("effective_to is before effective_from")
    fc = check_pdf(data, doc_type, file_name)
    if not fc.ok:
        raise ValueError("; ".join(fc.errors))
    cid = contract_id or suggest_contract_id(vendor_id, doc_type, parent_contract_id, effective_from)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{1,60}", cid):
        raise ValueError("contract id may only contain letters, digits, '.', '_' and '-'")
    settings.contracts_dir.mkdir(parents=True, exist_ok=True)
    (settings.contracts_dir / f"{cid}.pdf").write_bytes(data)
    row = {"contract_id": cid, "vendor_id": vendor_id, "doc_type": doc_type, "parent_contract_id": parent_contract_id,
           "title": title or f"{doc_type.title()} {cid}", "effective_from": effective_from.isoformat(),
           "effective_to": effective_to.isoformat() if effective_to else None, "file_path": f"contracts/{cid}.pdf"}
    execute("insert into contracts (contract_id, vendor_id, doc_type, parent_contract_id, title, effective_from, "
            "effective_to, file_path) values (%(contract_id)s, %(vendor_id)s, %(doc_type)s, %(parent_contract_id)s, "
            "%(title)s, %(effective_from)s, %(effective_to)s, %(file_path)s) on conflict (contract_id) do update set "
            "doc_type=excluded.doc_type, parent_contract_id=excluded.parent_contract_id, title=excluded.title, "
            "effective_from=excluded.effective_from, effective_to=excluded.effective_to, file_path=excluded.file_path",
            row)
    execute("insert into uploaded_files (contract_id, doc_type, file_name, sha256, size_bytes, pages, chars, "
            "uploaded_by) values (%s,%s,%s,%s,%s,%s,%s,%s)",
            (cid, doc_type, file_name, fc.sha256, fc.size_bytes, fc.pages, fc.chars, uploaded_by))
    idx = index_contract(row)
    cleared = invalidate_terms_cache(vendor_id)
    summary = {**row, **idx, "terms_cache_cleared": cleared, "warnings": fc.warnings}
    log_event("ui", "contract_ingested", summary)
    return summary


# ------------------------------------------------------------------ vendors
def next_vendor_id() -> str:
    from .db import fetch_all
    nums = [int(r["vendor_id"][1:]) for r in fetch_all("select vendor_id from vendors")
            if re.fullmatch(r"V\d+", r["vendor_id"])]
    return f"V{max(nums, default=0) + 1:03d}"


def register_vendor(vendor_id: str, name: str, address: str, email: str, bank_name: str, account_number: str,
                    valid_from: date, registered_by: str = "ui") -> dict[str, Any]:
    from .audit import log_event
    from .db import get_conn
    if not re.fullmatch(r"V\d{3,}", vendor_id):
        raise ValueError("vendor id must look like V007")
    if not name.strip():
        raise ValueError("vendor name is required")
    with get_conn() as conn:
        if conn.execute("select 1 from vendors where vendor_id=%s", (vendor_id,)).fetchone():
            raise ValueError(f"{vendor_id} already exists")
        conn.execute("insert into vendors (vendor_id, name, address, email) values (%s,%s,%s,%s)",
                     (vendor_id, name.strip(), address.strip(), email.strip()))
        if account_number.strip():   # no account = incomplete onboarding: payments will be refused until added
            conn.execute("insert into vendor_bank_history (vendor_id, bank_name, account_number, valid_from, source, "
                         "verified) values (%s,%s,%s,%s,'onboarding',true)",
                         (vendor_id, bank_name.strip(), account_number.strip(), valid_from))
    rec = {"vendor_id": vendor_id, "name": name, "bank_name": bank_name, "valid_from": valid_from.isoformat(),
           "registered_by": registered_by, "bank_account_on_file": bool(account_number.strip())}
    log_event("ui", "vendor_registered", rec)
    return rec


def record_bank_change(vendor_id: str, bank_name: str, account_number: str, valid_from: date,
                       verified_by: str) -> None:
    """A VERIFIED bank change (after a call-back): closes the current account and opens the new one."""
    from .audit import log_event
    from .db import get_conn
    with get_conn() as conn:
        conn.execute("update vendor_bank_history set valid_to=%s where vendor_id=%s and valid_to is null",
                     (valid_from.fromordinal(valid_from.toordinal() - 1), vendor_id))
        conn.execute("insert into vendor_bank_history (vendor_id, bank_name, account_number, valid_from, source, "
                     "verified) values (%s,%s,%s,%s,'verified_change',true)",
                     (vendor_id, bank_name.strip(), account_number.strip(), valid_from))
    log_event("ui", "bank_change_recorded", {"vendor_id": vendor_id, "bank_name": bank_name,
                                             "valid_from": valid_from.isoformat(), "verified_by": verified_by})
