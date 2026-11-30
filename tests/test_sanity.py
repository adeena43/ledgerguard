"""Sanity checks that catch the extraction mistakes seen with the smaller fallback model (dev run, SET-0009+)."""
import re

import ledgerguard.agents.contract_agent as ca
from ledgerguard.fraud_checks import fraud_checks
from ledgerguard.sanity import account_key, buyer_issue, invoice_issues

from tests.factories import FakeMemory, extraction, terms


def line():
    return dict(sku="PAP", ordered=10, received=10, qty=10, price=24.0)


def test_account_key_strips_label_words_and_spaces():
    assert account_key("Account PK23 JTFT 6632204807491094") == "PK23JTFT6632204807491094"
    assert account_key("pk23 jtft 6632204807491094") == "PK23JTFT6632204807491094"


def test_account_label_is_not_a_bank_change():
    x = extraction([line()], account="Account PK11 AAAA 1111 2222")
    mem = FakeMemory()
    mem.bank_history = lambda v: [dict(bank_name="B", account_number="PK11 AAAA 1111 2222", valid_from="2025-01-01",
                                       valid_to=None, recorded_at="2025-01-03T10:00:00Z", source="onboarding",
                                       verified=True)]
    assert [f.check_name for f in fraud_checks(x, mem) if f.severity != "info"] == []


def test_buyer_taken_as_vendor_is_detected():
    x = extraction([line()], vendor_name="Kestrel Retail Group (Pvt) Ltd, Plot 22, Sector 7, Karachi")
    assert buyer_issue(x.invoice) and "BUYER" in buyer_issue(x.invoice)
    x.invoice.vendor_name.value, x.invoice.vendor_name.quote = "Kestrel Retail Group (Pvt) Ltd", "Bill To: Kestrel"
    assert buyer_issue(x.invoice)


def test_clean_invoice_has_no_issues():
    x = extraction([line()], account="PK11 AAAA 1111 2222")
    assert invoice_issues(x.invoice) == []
    x.invoice.bank_account.value = "Account PK11 AAAA 1111 2222"
    assert len(invoice_issues(x.invoice)) == 1


def test_completeness_gaps_find_missing_amended_terms_and_rates(monkeypatch):
    sections = [{"contract_id": "C-VX", "section_id": "3", "section_title": "PRICING", "page": 1},
                {"contract_id": "C-VX", "section_id": "5", "section_title": "PAYMENT TERMS", "page": 1},
                {"contract_id": "C-VX-A1", "section_id": "2", "section_title": "AMENDED PRICING", "page": 1},
                {"contract_id": "C-VX-A1", "section_id": "3", "section_title": "AMENDED PAYMENT TERMS", "page": 1}]
    text = {("C-VX", "3"): "3. PRICING\nSKU | Description | Unit | Unit Price\nPAP | x | each | 24.00\nTON | t | each | 58.50",
            ("C-VX", "5"): "Buyer shall pay within 30 days (Net 30).",
            ("C-VX-A1", "2"): "SKU | Description | Old | New\nTON | t | 58.50 | 52.65",
            ("C-VX-A1", "3"): "From 2026-07-01 ... (Net 45)."}
    monkeypatch.setattr(ca, "_sections", lambda v: sections)
    monkeypatch.setattr(ca, "read_clause_text", lambda v, c, s: text[(c, s)])
    # test SKUs have no hyphen, so match 3-letter codes (but not the 'SKU' header)
    monkeypatch.setattr(ca, "_SKU_ROW", re.compile(r"^\s*(?!SKU)([A-Z]{3})\s+\|", re.M))
    assert ca.completeness_gaps("VX", terms()) == []                      # complete record
    t = terms()
    t.payment_terms = [p for p in t.payment_terms if p.contract_id == "C-VX"]   # the SET-0015 / V002 bug
    t.rates = [r for r in t.rates if r.contract_id == "C-VX"]
    gaps = ca.completeness_gaps("VX", t)
    assert any("Net 45 from C-VX-A1" in g for g in gaps) and any("TON from C-VX-A1" in g for g in gaps)


# ---------------------------------------------------------------- model choice + cached re-extraction
def test_strict_model_never_falls_back(monkeypatch):
    import dataclasses

    import ledgerguard.llm as llm
    monkeypatch.setattr(llm, "settings", dataclasses.replace(llm.settings, strict_model=True))
    assert llm._chain(fast=False) == [llm.settings.groq_model]
    monkeypatch.setattr(llm, "settings", dataclasses.replace(llm.settings, strict_model=False))
    assert len(llm._chain(fast=False)) >= 2


def test_bad_cache_is_reextracted_until_limit(monkeypatch, tmp_path):
    import types

    import ledgerguard.agents.extractor as ex
    import ledgerguard.pipeline as pl
    monkeypatch.setattr(pl, "settings", types.SimpleNamespace(data_dir=tmp_path))
    bad = extraction([line()], vendor_name="Kestrel Retail Group (Pvt) Ltd", set_id="S1")
    good = extraction([line()], set_id="S1")
    calls = []
    monkeypatch.setattr(ex, "run_extractor", lambda sid: calls.append(sid) or bad.model_copy(deep=True))
    for _ in range(5):                      # stays bad: redone only up to MAX_EXTRACT_ATTEMPTS times in total
        pl.get_extraction("S1")
    assert len(calls) == pl.MAX_EXTRACT_ATTEMPTS
    monkeypatch.setattr(ex, "run_extractor", lambda sid: calls.append(sid) or good.model_copy(deep=True))
    pl.get_extraction("S1", refresh=True)
    assert pl.get_extraction("S1").invoice.vendor_name.value == "Vexa Supplies Ltd"


# ---------------------------------------------------------------- SET-0014: skipped row + wrong vendor quote
def test_skipped_invoice_row_is_detected():
    from ledgerguard.sanity import lines_total_issue, serious_issues
    x = extraction([line(), dict(sku="TON", ordered=5, received=5, qty=5, price=58.5)])
    assert lines_total_issue(x.invoice) is None
    x.invoice.lines = x.invoice.lines[:1]                     # the model dropped a table row
    assert "row was probably skipped" in lines_total_issue(x.invoice)
    assert serious_issues(x.invoice)


def test_vendor_quote_must_contain_the_name():
    from ledgerguard.sanity import vendor_quote_issue
    x = extraction([line()])
    assert vendor_quote_issue(x.invoice) is None
    x.invoice.vendor_name.quote = "INVOICE"
    assert vendor_quote_issue(x.invoice)
    x.invoice.vendor_name.quote = "INVOICE  Vexa   Supplies Ltd"   # extra words / spacing are fine
    assert vendor_quote_issue(x.invoice) is None


def test_cached_extraction_with_skipped_row_is_redone(monkeypatch, tmp_path):
    import types

    import ledgerguard.agents.extractor as ex
    import ledgerguard.pipeline as pl
    monkeypatch.setattr(pl, "settings", types.SimpleNamespace(data_dir=tmp_path))
    bad = extraction([line(), dict(sku="TON", ordered=5, received=5, qty=5, price=58.5)], set_id="S2")
    bad.invoice.lines = bad.invoice.lines[:1]
    good = extraction([line(), dict(sku="TON", ordered=5, received=5, qty=5, price=58.5)], set_id="S2")
    results = iter([bad, good])
    monkeypatch.setattr(ex, "run_extractor", lambda sid: next(results).model_copy(deep=True))
    assert len(pl.get_extraction("S2").invoice.lines) == 1     # first extraction (bad) is cached
    assert len(pl.get_extraction("S2").invoice.lines) == 2     # next run detects it and re-extracts
