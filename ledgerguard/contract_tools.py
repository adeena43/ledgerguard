"""Hierarchical contract-retrieval tools (proposal Objective 2).

list_contracts -> check_amendments -> read_clause, plus search_clauses (vector search).
Tools are created PER VENDOR (closure), so an agent can never read another vendor's contracts.
They are read-only: no contract agent has access to action tools.
"""
from __future__ import annotations

from langchain_core.tools import tool

from .db import fetch_all
from .retrieval import vector_search


def _contracts(vendor_id: str) -> list[dict]:
    return fetch_all(
        "select contract_id, doc_type, parent_contract_id, effective_from, effective_to "
        "from contracts where vendor_id=%s order by effective_from, contract_id", (vendor_id,))


def _sections(vendor_id: str) -> list[dict]:
    return fetch_all(
        "select contract_id, section_id, section_title, min(page) as page from contract_chunks "
        "where vendor_id=%s group by 1,2,3 order by contract_id, section_id::int", (vendor_id,))


def list_contracts_text(vendor_id: str) -> str:
    secs = _sections(vendor_id)
    out = []
    for c in _contracts(vendor_id):
        parent = f", amends {c['parent_contract_id']}" if c["parent_contract_id"] else ""
        out.append(f"{c['contract_id']} ({c['doc_type']}{parent}) effective {c['effective_from']} "
                   f"to {c['effective_to']}")
        for s in secs:
            if s["contract_id"] == c["contract_id"] and s["section_id"] != "0":
                out.append(f"   section {s['section_id']}: {s['section_title']} (page {s['page']})")
    return "\n".join(out) or f"No contracts found for vendor {vendor_id}."


def read_clause_text(vendor_id: str, contract_id: str, section_id: str) -> str:
    rows = fetch_all(
        "select page, section_title, text from contract_chunks where vendor_id=%s and contract_id=%s "
        "and section_id=%s order by chunk_index", (vendor_id, contract_id, str(section_id)))
    if not rows:
        return f"No section {section_id} in {contract_id} for vendor {vendor_id}."
    return "\n".join(f"[{contract_id} section {section_id} {r['section_title']}, page {r['page']}]\n{r['text']}"
                     for r in rows)


def make_tools(vendor_id: str):
    @tool
    def list_contracts() -> str:
        """List this vendor's contracts and amendments with effective dates and their numbered sections."""
        return list_contracts_text(vendor_id)

    @tool
    def check_amendments(contract_id: str) -> str:
        """List amendments to a base contract, with the date each takes effect and the sections it contains."""
        rows = [c for c in _contracts(vendor_id) if c["parent_contract_id"] == contract_id]
        if not rows:
            return f"{contract_id} has no amendments."
        secs = _sections(vendor_id)
        out = []
        for a in rows:
            titles = [f"{s['section_id']}: {s['section_title']}" for s in secs
                      if s["contract_id"] == a["contract_id"] and s["section_id"] != "0"]
            out.append(f"{a['contract_id']} takes effect {a['effective_from']}; sections: {'; '.join(titles)}")
        return "\n".join(out)

    @tool
    def read_clause(contract_id: str, section_id: str) -> str:
        """Read the full text of one numbered section of a contract or amendment, with its page number."""
        return read_clause_text(vendor_id, contract_id, section_id)

    @tool
    def search_clauses(query: str) -> str:
        """Semantic search over this vendor's contract sections. Returns the top 3 matching sections."""
        res = vector_search(query, vendor_id, k=3)
        return "\n\n".join(f"[{r['contract_id']} section {r['section_id']} {r['section_title']}, "
                           f"page {r['page']}, score {r['score']:.2f}]\n{r['text']}" for r in res)

    return [list_contracts, check_amendments, read_clause, search_clauses]
