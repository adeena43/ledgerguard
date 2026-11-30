"""Benchmark test: on ALL 120 generated sets, with perfect inputs, both agents must find exactly the
seeded problems (right type, right SKU), raise nothing else, and cite real PDF lines.

Needs data/ (generated PDFs) but no API keys and no database (vendor memory from vendors.json).
"""
import json

import pytest

from ledgerguard.agents.fraud import run_fraud
from ledgerguard.agents.reconciler import run_reconciler
from ledgerguard.citations import check_citation
from ledgerguard.config import settings
from ledgerguard.gold import (FRAUD_TYPES, RECON_TYPES, expected_types, extraction_from_gold, load_labels,
                              terms_from_gold)
from ledgerguard.parsing import load_set
from ledgerguard.vendor_memory import JsonMemory

MANIFEST = settings.data_dir / "manifest.json"
pytestmark = pytest.mark.skipif(not MANIFEST.exists(), reason="run scripts.generate_data first")
SETS = [m["set_id"] for m in json.loads(MANIFEST.read_text(encoding="utf-8"))] if MANIFEST.exists() else []
MEM = JsonMemory() if MANIFEST.exists() else None


def norm(pairs):
    return {(t, s if t in RECON_TYPES else None) for t, s in pairs}


@pytest.mark.parametrize("set_id", SETS)
def test_agents_find_exactly_the_seeded_problems(set_id):
    docs, labels = load_set(set_id), load_labels(set_id)
    x = extraction_from_gold(set_id, docs)
    rec = run_reconciler(x, terms_from_gold(labels["vendor_id"]), explain=False)
    fr = run_fraud(x, MEM, explain=False)
    for rep, universe in ((rec, RECON_TYPES), (fr, FRAUD_TYPES)):
        serious = [f for f in rep.findings if f.severity != "info"]
        assert all(f.check_name in universe or f.check_name == "vendor_mismatch" for f in serious), \
            [f.check_name for f in serious]
        assert norm((f.check_name, f.sku) for f in serious) == norm(expected_types(labels, universe))
    for f in rec.findings + fr.findings:                       # every document citation is real
        for e in f.evidence:
            if e.doc in docs:
                assert check_citation(docs[e.doc], e.page, e.quote, []) is None, (f.check_name, e)
