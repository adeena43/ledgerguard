"""Contract agent robustness (no Groq / Supabase: the DB helpers and LLM calls are replaced by fakes).

Reproduces the V005 failure: the tool loop stops after list_contracts, so the structured call gets no clause
text. The coverage check must read the skipped key sections itself, and an empty record must never be cached.
"""
import pytest
from langchain_core.messages import ToolMessage

import ledgerguard.agents.contract_agent as ca
from tests.factories import terms as fake_terms

SECTIONS = [
    {"contract_id": "C-V5", "section_id": "1", "section_title": "PARTIES", "page": 1},
    {"contract_id": "C-V5", "section_id": "3", "section_title": "PRICING", "page": 1},
    {"contract_id": "C-V5", "section_id": "4", "section_title": "VOLUME DISCOUNTS", "page": 1},
    {"contract_id": "C-V5", "section_id": "5", "section_title": "PAYMENT TERMS", "page": 1},
    {"contract_id": "C-V5-A1", "section_id": "2", "section_title": "AMENDED PRICING", "page": 1},
]


@pytest.fixture
def fakes(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr(ca, "_sections", lambda v: SECTIONS)
    monkeypatch.setattr(ca, "list_contracts_text", lambda v: "C-V5 (contract) effective 2026-01-01 to 2026-12-31")
    monkeypatch.setattr(ca, "read_clause_text",
                        lambda v, c, s: f"[{c} section {s} TITLE, page 1]\ntext of {c} s{s}")
    monkeypatch.setattr(ca, "_cache_path", lambda v, m: tmp_path / f"{v}__{m}.json")
    monkeypatch.setattr(ca, "check_terms", lambda t: {"checked": 0, "valid": 0, "invalid": []})

    def structured(vendor_id, context, fast, hint=""):
        seen["context"] = context
        return seen.get("result", fake_terms())
    monkeypatch.setattr(ca, "_structured_terms", structured)
    return seen


def loop_reading(*markers):
    """Fake tool loop whose transcript contains the given '[cid section sid ' markers."""
    def _loop(vendor_id, system, task, fast=False):
        msgs = [ToolMessage(content="C-V5 (contract) effective 2026-01-01", tool_call_id="1")]
        msgs += [ToolMessage(content=f"{m}X, page 1]\nclause", tool_call_id=str(i)) for i, m in enumerate(markers, 2)]
        return msgs, ["list_contracts()"]
    return _loop


def test_missing_sections_ignores_non_key_and_read_ones(fakes):
    ctx = "[C-V5 section 3 PRICING, page 1]"
    assert ca.missing_sections("V5", ctx) == [("C-V5", "4"), ("C-V5", "5"), ("C-V5-A1", "2")]


def test_agent_that_stops_early_is_topped_up(fakes, monkeypatch):
    monkeypatch.setattr(ca, "_tool_loop", loop_reading())          # read nothing but the contract list
    res = ca.get_contract_terms("V5", "agent", use_cache=False)
    assert [c for c in res.tool_calls if c.startswith("topup:")] == [
        "topup:read_clause(contract_id=C-V5, section_id=3)", "topup:read_clause(contract_id=C-V5, section_id=4)",
        "topup:read_clause(contract_id=C-V5, section_id=5)", "topup:read_clause(contract_id=C-V5-A1, section_id=2)"]
    assert "text of C-V5-A1 s2" in fakes["context"]


def test_complete_agent_run_needs_no_topup(fakes, monkeypatch):
    monkeypatch.setattr(ca, "_tool_loop", loop_reading("[C-V5 section 3 ", "[C-V5 section 4 ", "[C-V5 section 5 ",
                                                      "[C-V5-A1 section 2 "))
    res = ca.get_contract_terms("V5", "agent", use_cache=False)
    assert not any(c.startswith("topup:") for c in res.tool_calls)


def test_empty_record_raises_and_is_not_cached(fakes, monkeypatch, tmp_path):
    monkeypatch.setattr(ca, "_tool_loop", loop_reading())
    fakes["result"] = fake_terms().model_copy(update={"rates": []})
    with pytest.raises(RuntimeError, match="no rates"):
        ca.get_contract_terms("V5", "agent", use_cache=False)
    assert not (tmp_path / "V5__agent.json").exists()


def test_pipeline_marks_failed_run(monkeypatch):
    import ledgerguard.audit as audit
    import ledgerguard.pipeline as pl
    import ledgerguard.store as store
    calls = []
    monkeypatch.setattr(store, "create_run", lambda set_id, config: "RUN-1")
    monkeypatch.setattr(store, "finish_run", lambda run_id, status, result, ms, decision=None:
                        calls.append(("finish", run_id, status)))
    monkeypatch.setattr(audit, "log_event", lambda actor, event, payload, run_id=None, set_id=None:
                        calls.append((actor, event)))

    def boom(*a, **k):
        raise RuntimeError("groq down")
    monkeypatch.setattr(pl, "load_inputs", boom)
    with pytest.raises(RuntimeError):
        pl.run_pipeline("SET-0001", save=True)
    assert ("finish", "RUN-1", "failed") in calls and ("supervisor", "run_failed") in calls


def test_unindexed_vendor_fails_fast_without_llm(fakes, monkeypatch):
    monkeypatch.setattr(ca, "_sections", lambda v: [])
    monkeypatch.setattr(ca, "_tool_loop", lambda *a, **k: pytest.fail("LLM must not be called"))
    with pytest.raises(RuntimeError, match="index_contracts --missing"):
        ca.get_contract_terms("V5", "agent", use_cache=False)
