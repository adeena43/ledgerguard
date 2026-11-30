"""Contract retrieval over pgvector.

`vector_search` is the FIXED TOP-K BASELINE (proposal Objective 2). The contract agent (Step 6)
builds its hierarchical tools (list sections / search / read clause / amendments) on top of these queries.
"""
from __future__ import annotations

from typing import Any

from .db import fetch_all, to_vector
from .embeddings import embed_query
from .observability import step

_COLS = """c.id, c.contract_id, c.section_id, c.section_title, c.page, c.text,
           k.doc_type, k.parent_contract_id, k.effective_from, k.effective_to"""


def _docs(rows: list[dict[str, Any]]) -> dict:
    """LangSmith renders retriever spans that return {"documents": [{page_content, metadata}]}."""
    return {"documents": [{"page_content": r.get("text", ""),
                           "metadata": {k: str(r.get(k)) for k in ("contract_id", "section_id", "section_title",
                                                                    "page", "doc_type", "score")}} for r in rows]}


@step("contract_vector_search", "retriever", outputs=_docs)
def vector_search(query: str, vendor_id: str, k: int = 3,
                  contract_id: str | None = None) -> list[dict[str, Any]]:
    v = to_vector(embed_query(query))
    sql = f"""
        select {_COLS}, 1 - (c.embedding <=> %(v)s::vector) as score
        from contract_chunks c join contracts k on k.contract_id = c.contract_id
        where c.vendor_id = %(vendor)s {"and c.contract_id = %(cid)s" if contract_id else ""}
        order by c.embedding <=> %(v)s::vector
        limit %(k)s"""
    return fetch_all(sql, {"v": v, "vendor": vendor_id, "cid": contract_id, "k": k})


def embedding_text(contract: dict[str, Any], chunk: dict[str, Any]) -> str:
    """What we embed: a short context header + the exact chunk text (the header is NOT stored as text)."""
    return (f"Vendor {contract['vendor_id']} | {contract['doc_type']} {contract['contract_id']} | "
            f"effective {contract['effective_from']} to {contract['effective_to']} | "
            f"Section {chunk['section_id']} {chunk['section_title']}\n{chunk['text']}")
