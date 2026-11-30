"""Risk score, tiers and hard overrides (proposal Objective 6, build step 10). Pure code, no LLM.

    score 0-100  ->  tier:  0-19 auto (system clears)  |  20-49 review (reviewer)  |  50+ escalate (senior)

The score is a transparent sum of listed points (every point has a written reason). HARD OVERRIDES then
set a MINIMUM tier regardless of the score, e.g. a bank-detail change always needs senior sign-off.
A deterministic 5% audit sample sends some would-be-auto sets to a reviewer anyway (same set -> same result).
Thresholds live in config.py; tune weights on the dev split only.
"""
from __future__ import annotations

import hashlib

from pydantic import BaseModel, Field

from .config import settings
from .observability import step
from .schemas import Finding

TIERS = ["auto", "review", "escalate"]
ROLE = {"auto": "system_auto", "review": "reviewer", "escalate": "senior"}

# points per finding (before severity scaling)
WEIGHTS: dict[str, int] = {
    # fraud / security
    "bank_change": 60, "lookalike_vendor": 60, "vendor_mismatch": 50, "duplicate": 50, "prompt_injection": 50,
    # reconciliation
    "missing_contract": 40, "unordered_item": 30, "contract_term": 30, "quantity": 25, "unit_price": 25, "rate_validity": 25,
    "line_arithmetic": 20, "total_arithmetic": 20, "volume_discount": 20, "references": 15,
    "payment_terms": 15, "due_date": 5,
    # context (info-level): vendor history
    "recent_bank_change": 10, "dispute_history": 5,
}
SEVERITY_SCALE = {"high": 1.0, "medium": 1.0, "low": 0.4, "info": 1.0}
DEFAULT_WEIGHT = 15
UNVERIFIED_POINTS, REJECTED_POINTS = 10, 15
CITATION_POINTS, SANITY_POINTS = 10, 15
MAX_IMPACT_POINTS = 15        # 1 point per 1% of the invoice total that is overbilled

# check -> (minimum tier, reason)
OVERRIDES: dict[str, tuple[str, str]] = {
    "prompt_injection": ("escalate", "document tries to instruct the AI (prompt injection)"),
    "bank_change": ("escalate", "bank details differ from the verified vendor record"),
    "lookalike_vendor": ("escalate", "vendor name imitates a registered vendor"),
    "vendor_mismatch": ("escalate", "invoice vendor does not match the purchase-order vendor"),
    "duplicate": ("escalate", "invoice number already processed (possible double payment)"),
    "missing_contract": ("escalate", "no contract on file for this vendor: prices and terms cannot be verified"),
}


class RiskAssessment(BaseModel):
    score: int
    tier: str                                   # auto | review | escalate
    required_role: str                          # system_auto | reviewer | senior
    score_tier: str                             # tier from the score alone (before overrides)
    components: list[tuple[str, int]] = Field(default_factory=list)   # (reason, points)
    overrides: list[str] = Field(default_factory=list)
    audit_sampled: bool = False

    @property
    def route(self) -> str:
        return "auto_clear" if self.tier == "auto" else "human_review"


def tier_for_score(score: int) -> str:
    if score >= settings.escalate_threshold:
        return "escalate"
    return "review" if score >= settings.review_threshold else "auto"


def _max_tier(a: str, b: str) -> str:
    return a if TIERS.index(a) >= TIERS.index(b) else b


def audit_sampled(set_id: str, rate: float | None = None) -> bool:
    """Deterministic pseudo-random sample: the same set always gets the same answer."""
    rate = settings.audit_sample_rate if rate is None else rate
    h = int(hashlib.sha256(f"ledgerguard-audit:{set_id}".encode()).hexdigest(), 16) % 10_000
    return h < rate * 10_000


@step("risk_scoring", "tool", inputs=lambda i: {"set_id": i.get("set_id"), "invoice_total": i.get("invoice_total"),
                                                 "findings": [f"{f.check_name}/{f.severity}/{f.verification}"
                                                              for f in i.get("findings") or []]},
      outputs=lambda r: r.model_dump(mode="json"))
def assess(findings: list[Finding], set_id: str, invoice_total: float = 0.0,
           extraction_check: dict | None = None, audit_rate: float | None = None) -> RiskAssessment:
    comps: list[tuple[str, int]] = []
    overrides: list[tuple[str, str]] = []          # (min tier, reason)

    impact = 0.0
    for f in findings:
        pts = round(WEIGHTS.get(f.check_name, DEFAULT_WEIGHT) * SEVERITY_SCALE.get(f.severity, 1.0))
        comps.append((f"{f.check_name}{' ' + f.sku if f.sku else ''} ({f.severity})", pts))
        impact += max(f.amount_impact, 0.0) if f.check_name != "duplicate" else 0.0
        if f.verification == "rejected":
            comps.append((f"{f.finding_id or f.check_name}: Observer rejected the claim", REJECTED_POINTS))
            overrides.append(("review", f"{f.check_name}: claim failed verification"))
        elif f.verification == "unverified":
            comps.append((f"{f.finding_id or f.check_name}: Observer could not verify the claim", UNVERIFIED_POINTS))
            overrides.append(("review", f"{f.check_name}: claim could not be verified"))
        if f.check_name in OVERRIDES and f.severity != "info":
            overrides.append(OVERRIDES[f.check_name])
        elif f.severity in ("medium", "high"):
            overrides.append(("review", f"material finding: {f.check_name}"))

    if impact > 0 and invoice_total > 0:
        pts = min(MAX_IMPACT_POINTS, round(100 * impact / invoice_total))
        if pts:
            comps.append((f"overbilled USD {impact:,.2f} ({100 * impact / invoice_total:.1f}% of invoice)", pts))

    cc = extraction_check or {}
    if cc.get("invalid"):
        comps.append((f"{len(cc['invalid'])} extracted value(s) with an invalid citation", CITATION_POINTS))
        overrides.append(("review", "extraction has invalid citations"))
    if cc.get("sanity_issues"):
        comps.append(("extraction failed a sanity check", SANITY_POINTS))
        overrides.append(("review", "extraction failed a sanity check"))
    if invoice_total >= settings.high_value_threshold:
        overrides.append(("escalate", f"high-value invoice (>= USD {settings.high_value_threshold:,.0f})"))

    score = min(100, sum(p for _, p in comps))
    score_tier = tier = tier_for_score(score)
    for min_tier, _ in overrides:
        tier = _max_tier(tier, min_tier)
    sampled = tier == "auto" and audit_sampled(set_id, audit_rate)
    reasons = list(dict.fromkeys(r for _, r in overrides))
    if sampled:
        tier = "review"
        reasons.append(f"random audit sample ({(settings.audit_sample_rate if audit_rate is None else audit_rate):.0%})")
    return RiskAssessment(score=score, tier=tier, required_role=ROLE[tier], score_tier=score_tier,
                          components=comps, overrides=reasons, audit_sampled=sampled)
