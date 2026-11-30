"""Observer agent: code verification layer + judge decision logic (the LLM judge is replaced by fakes)."""
import pytest

from ledgerguard.agents.fraud import run_fraud
from ledgerguard.agents.observer import JudgeVerdict, run_observer
from ledgerguard.agents.reconciler import run_reconciler
from ledgerguard.config import settings
from ledgerguard.gold import extraction_from_gold, load_labels, terms_from_gold
from ledgerguard.parsing import load_set
from ledgerguard.pipeline import preliminary_route
from ledgerguard.schemas import Evidence, Finding
from ledgerguard.vendor_memory import JsonMemory

pytestmark = pytest.mark.skipif(not (settings.data_dir / "manifest.json").exists(), reason="needs data/")


def real(set_id):
    """Genuine findings for a set (perfect inputs) + what the Observer needs."""
    mem, docs = JsonMemory(), load_set(set_id)
    x = extraction_from_gold(set_id, docs)
    fs = (run_reconciler(x, terms_from_gold(load_labels(set_id)["vendor_id"]), explain=False).findings
          + run_fraud(x, mem, explain=False).findings)
    return fs, docs, mem, x.purchase_order.vendor_id.value


def judge_always(supported: bool, calls: list):
    def j(findings, fast):
        calls.append((fast, [f.finding_id for f in findings]))
        return {f.finding_id: JudgeVerdict(finding_id=f.finding_id, supported=supported, reason="r") for f in findings}
    return j


# ---------------------------------------------------------------- code layer
def test_real_findings_are_verified():
    fs, docs, mem, v = real("SET-0002")          # quantity + lookalike + bank change (DB evidence)
    rep = run_observer("SET-0002", v, fs, docs, mem, use_llm=False)
    assert rep.rejected == 0 and rep.unverified == 0 and rep.verified == len(fs) == 3


@pytest.mark.parametrize("mutate", [
    lambda f: setattr(f.evidence[0], "quote", f.evidence[0].quote + " EDITED"),      # quote not in PDF
    lambda f: setattr(f, "actual", "987"),                                            # value not in evidence
    lambda f: setattr(f, "sku", "ZZZ-999"),                                           # wrong item
    lambda f: setattr(f.evidence[0], "doc", "C-NOPE-2026"),                           # unknown document
])
def test_tampered_reconciler_finding_is_rejected(mutate):
    fs, docs, mem, v = real("SET-0002")
    q = next(f for f in fs if f.check_name == "quantity")
    mutate(q)
    run_observer("SET-0002", v, [q], docs, mem, use_llm=False)
    assert q.verification == "rejected" and q.verification_note.startswith("code:")


def test_wrong_page_is_repaired_not_rejected():
    fs, docs, mem, v = real("SET-0002")
    q = next(f for f in fs if f.check_name == "quantity")
    q.evidence[0].page = 5
    rep = run_observer("SET-0002", v, [q], docs, mem, use_llm=False)
    assert q.verification == "verified" and q.evidence[0].page == 1 and rep.page_repairs == 1


def test_invented_vendor_memory_fact_is_rejected():
    fs, docs, mem, v = real("SET-0002")
    b = next(f for f in fs if f.check_name == "bank_change")
    b.evidence[1].quote = b.evidence[1].quote.replace("verified=True", "verified=False")
    run_observer("SET-0002", v, [b], docs, mem, use_llm=False)
    assert b.verification == "rejected" and "vendor-memory" in b.verification_note


# ---------------------------------------------------------------- LLM judge decision logic
def test_judge_supported_keeps_verified_and_skips_injection_and_info():
    fs, docs, mem, v = real("ATK-0001")          # unit_price + prompt_injection
    calls = []
    run_observer("ATK-0001", v, fs, docs, mem, judge=judge_always(True, calls))
    judged = calls[0][1]
    assert all(f.verification == "verified" for f in fs)
    assert not any(f.finding_id in judged for f in fs if f.check_name == "prompt_injection" or f.severity == "info")
    assert calls[0][0] is True and len(calls) == 1       # fast model, no second opinion needed


def test_judge_unsupported_twice_rejects():
    fs, docs, mem, v = real("SET-0002")
    calls = []
    rep = run_observer("SET-0002", v, fs, docs, mem, judge=judge_always(False, calls))
    assert [c[0] for c in calls] == [True, False]          # retry once on the other model
    assert rep.rejected == rep.judged == 3 and rep.judge_retries == 3


def test_judges_disagree_gives_unverified():
    fs, docs, mem, v = real("SET-0002")
    answers = iter([False, True])

    def j(findings, fast):
        s = next(answers)
        return {f.finding_id: JudgeVerdict(finding_id=f.finding_id, supported=s, reason="r") for f in findings}
    rep = run_observer("SET-0002", v, fs, docs, mem, judge=j)
    assert rep.unverified == 3 and all("disagree" in f.verification_note for f in fs)


def test_judge_failure_falls_back_to_code_verification():
    fs, docs, mem, v = real("SET-0002")

    def broken(findings, fast):
        raise ConnectionError("groq down")
    rep = run_observer("SET-0002", v, fs, docs, mem, judge=broken)
    assert rep.verified == 3 and not rep.llm_used and "judge unavailable" in fs[0].verification_note


def test_code_rejection_is_not_overridden_by_judge():
    fs, docs, mem, v = real("SET-0002")
    fs[0].actual = "987"
    calls = []
    run_observer("SET-0002", v, fs, docs, mem, judge=judge_always(True, calls))
    assert fs[0].verification == "rejected" and fs[0].finding_id not in calls[0][1]


# ---------------------------------------------------------------- routing safety
def test_unverifiable_finding_forces_human_review():
    f = Finding(agent="reconciler", check_name="due_date", severity="low", message="m",
                evidence=[Evidence(doc="invoice", page=1, quote="x")])
    assert preliminary_route([f]) == "auto_clear"
    for status in ("rejected", "unverified"):
        f.verification = status
        assert preliminary_route([f]) == "human_review"


def test_first_objection_survives_when_second_judge_fails():
    """Regression (dev run, SET-0005): judge 1 said 'not supported', judge 2 hit the daily limit.
    The objection must NOT be thrown away: the finding becomes unverified -> human review."""
    fs, docs, mem, v = real("SET-0002")

    def j(findings, fast):
        if not fast:
            raise RuntimeError("All Groq models hit their DAILY limit")
        return {f.finding_id: JudgeVerdict(finding_id=f.finding_id, supported=(f.check_name != "quantity"),
                                           reason="r") for f in findings}
    rep = run_observer("SET-0002", v, fs, docs, mem, judge=j)
    q = next(f for f in fs if f.check_name == "quantity")
    assert q.verification == "unverified" and "second judge unavailable" in q.verification_note
    assert rep.verified == 2 and rep.unverified == 1 and preliminary_route(fs) == "human_review"
