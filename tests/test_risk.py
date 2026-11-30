"""Risk score, tiers, hard overrides, audit sample, Wilson intervals (pure code, no LLM / DB)."""
import pytest

from ledgerguard.risk import assess, audit_sampled, tier_for_score
from ledgerguard.schemas import Finding
from ledgerguard.stats import wilson

NO_AUDIT = 0.0


def f(check, severity="high", impact=0.0, verification="verified", sku=None):
    return Finding(agent="x", check_name=check, severity=severity, message="m", amount_impact=impact,
                   verification=verification, sku=sku)


def test_thresholds_from_config():
    assert [tier_for_score(s) for s in (0, 19, 20, 49, 50, 100)] == \
        ["auto", "auto", "review", "review", "escalate", "escalate"]


def test_clean_set_is_auto_cleared_by_the_system():
    r = assess([], "S", 1000, audit_rate=NO_AUDIT)
    assert (r.score, r.tier, r.required_role, r.route) == (0, "auto", "system_auto", "auto_clear")


def test_info_context_alone_stays_auto():
    r = assess([f("dispute_history", "info"), f("recent_bank_change", "info")], "S", 1000, audit_rate=NO_AUDIT)
    assert r.score == 15 and r.tier == "auto" and not r.overrides


def test_single_material_finding_goes_to_reviewer_even_with_low_score():
    r = assess([f("payment_terms", "medium")], "S", 1000, audit_rate=NO_AUDIT)
    assert r.score == 15 and r.score_tier == "auto" and r.tier == "review"     # override beats the score
    assert "material finding: payment_terms" in r.overrides


def test_low_severity_is_scaled_down():
    r = assess([f("unit_price", "low")], "S", 1000, audit_rate=NO_AUDIT)
    assert r.score == 10 and r.tier == "auto"


@pytest.mark.parametrize("check", ["bank_change", "lookalike_vendor", "vendor_mismatch", "duplicate",
                                   "prompt_injection"])
def test_fraud_and_security_signals_always_need_a_senior(check):
    r = assess([f(check)], "S", 1000, audit_rate=NO_AUDIT)
    assert r.tier == "escalate" and r.required_role == "senior"


def test_many_reconciliation_issues_escalate_by_score():
    r = assess([f("quantity"), f("unit_price")], "S", 1000, audit_rate=NO_AUDIT)
    assert r.score == 50 and r.tier == "escalate"


def test_overbilled_share_adds_points_capped():
    assert assess([f("quantity", impact=50)], "S", 1000, audit_rate=NO_AUDIT).score == 25 + 5
    assert assess([f("quantity", impact=900)], "S", 1000, audit_rate=NO_AUDIT).score == 25 + 15


def test_observer_doubt_adds_points_and_forces_review():
    r = assess([f("due_date", "low", verification="unverified")], "S", 1000, audit_rate=NO_AUDIT)
    assert r.score == 2 + 10 and r.tier == "review"
    r = assess([f("due_date", "low", verification="rejected")], "S", 1000, audit_rate=NO_AUDIT)
    assert r.score == 2 + 15 and r.tier == "review"


def test_bad_extraction_forces_review():
    r = assess([], "S", 1000, extraction_check={"invalid": [{"x": 1}], "sanity_issues": ["y"]}, audit_rate=NO_AUDIT)
    assert r.score == 25 and r.tier == "review"


def test_high_value_invoice_needs_senior():
    assert assess([], "S", 30_000, audit_rate=NO_AUDIT).tier == "escalate"


def test_score_is_capped_at_100():
    assert assess([f("bank_change"), f("duplicate"), f("prompt_injection")], "S", 1000, audit_rate=NO_AUDIT).score == 100


def test_audit_sample_is_deterministic_and_about_the_right_size():
    picks = [audit_sampled(f"SET-{i:05d}", 0.05) for i in range(4000)]
    assert picks == [audit_sampled(f"SET-{i:05d}", 0.05) for i in range(4000)]
    assert 0.035 < sum(picks) / len(picks) < 0.065
    sid = next(f"SET-{i:05d}" for i in range(4000) if picks[i])
    r = assess([], sid, 1000, audit_rate=0.05)
    assert r.tier == "review" and r.audit_sampled and "random audit sample" in r.overrides[-1]
    assert assess([], sid, 1000, audit_rate=0.0).tier == "auto"


def test_wilson_interval():
    lo, hi = wilson(0, 86)
    assert lo == 0.0 and 0.03 < hi < 0.05
    lo, hi = wilson(54, 54)
    assert hi == 1.0 and 0.9 < lo < 0.95
    assert wilson(0, 0) == (0.0, 1.0)
