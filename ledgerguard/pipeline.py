"""End-to-end pipeline: Extractor -> Contract agent -> Reconciler -> Fraud agent -> Observer (-> DB + audit log).

This is the plain-Python version of the flow. The LangGraph supervisor (step 11) will call these same
functions as graph nodes and add the human-approval interrupt. Risk tiers (step 10): ledgerguard/risk.py.

source="live": real Extractor (cached in data/cache/extractions/) + real Contract agent (cached).
source="gold": oracle inputs from gold.py (evaluation only, no Groq/Jina calls).
"""
from __future__ import annotations

import time
from typing import Any, Literal

from pydantic import BaseModel, Field

from .progress import say
from .config import settings
from .agents.observer import ObserverReport
from .risk import RiskAssessment, assess
from .schemas import AgentReport, ContractTerms, Extraction, Finding

Source = Literal["live", "gold"]
MAX_EXTRACT_ATTEMPTS = 3   # cached extractions failing the buyer/vendor sanity check are redone up to this


class PipelineResult(BaseModel):
    set_id: str
    vendor_id: str
    source: str
    contract_method: str
    run_id: str | None = None
    extraction_citations: dict = Field(default_factory=dict)
    contract_citations: dict = Field(default_factory=dict)
    reconciler: AgentReport
    fraud: AgentReport
    observer: ObserverReport | None = None   # None when run with observer=False (ablation)
    config: str = "full"                      # full | no_observer | topk  (runs.config)
    risk: RiskAssessment | None = None
    preliminary_route: str = ""          # auto_clear | human_review  (= risk.route)
    latency_ms: int = 0

    @property
    def findings(self) -> list[Finding]:
        return self.reconciler.findings + self.fraud.findings


# ------------------------------------------------------------------ cached inputs
def get_extraction(set_id: str, refresh: bool = False) -> Extraction:
    """Extractor output, cached per set (an extraction costs ~1 min of Groq quota)."""
    path = settings.data_dir / "cache" / "extractions" / f"{set_id}.json"
    attempts = 0
    if path.exists() and not refresh:
        x = Extraction.model_validate_json(path.read_text(encoding="utf-8"))
        from .sanity import serious_issues
        issues = serious_issues(x.invoice)
        cc = x.citation_check
        attempts = cc.get("extract_attempts", 1 if "sanity_issues" in cc else 0)
        # a cache with a serious extraction error is redone, at most MAX_EXTRACT_ATTEMPTS times in total
        if not issues or attempts >= MAX_EXTRACT_ATTEMPTS:
            from .observability import mark
            mark("extraction_cache_hit", set_id=set_id, model=cc.get("model"), file=str(path.name),
                 note="extraction reused from data/cache/extractions - no LLM call in this run "
                      "(UI: 'Ignore cache' / CLI: --refresh to re-extract)")
            return x
        say(f"  [extractor] cached {set_id} (model {cc.get('model', 'unknown')}): {issues[0][:70]}... "
              f"-> re-extracting (attempt {attempts + 1}/{MAX_EXTRACT_ATTEMPTS})")
    from .agents.extractor import run_extractor
    x = run_extractor(set_id)
    x.citation_check["extract_attempts"] = attempts + 1
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(x.model_dump_json(indent=2), encoding="utf-8")
    return x


def get_terms(vendor_id: str, method: str = "agent", refresh: bool = False) -> tuple[ContractTerms, dict]:
    from .agents.contract_agent import get_contract_terms   # caches in data/cache/contract_terms/
    r = get_contract_terms(vendor_id, method, use_cache=not refresh)
    return r.terms, r.citation_check


def load_inputs(set_id: str, source: Source = "live", contract_method: str = "agent",
                refresh: bool = False) -> tuple[Extraction, ContractTerms, dict]:
    if source == "gold":
        from .gold import extraction_from_gold, load_labels, terms_from_gold
        x = extraction_from_gold(set_id)
        return x, terms_from_gold(load_labels(set_id)["vendor_id"]), {"source": "gold"}
    x = get_extraction(set_id, refresh)
    terms, cc = get_terms(x.purchase_order.vendor_id.value.strip(), contract_method, refresh)
    return x, terms, cc


def preliminary_route(findings: list[Finding]) -> str:
    """Placeholder until step 10: any medium/high finding -> human review.
    A finding the Observer rejected or could not verify ALSO forces human review: an agent mistake must
    never turn into an automatic approval."""
    if any(f.verification in ("rejected", "unverified") for f in findings):
        return "human_review"
    return "human_review" if any(f.severity in ("medium", "high") for f in findings) else "auto_clear"


# ------------------------------------------------------------------ the pipeline
def run_pipeline(set_id: str, source: Source = "live", contract_method: str = "agent", memory: Any = None,
                 explain: bool = True, save: bool = True, register: bool = False,
                 refresh: bool = False, observer: bool = True, judge: bool | None = None,
                 audit_rate: float | None = None) -> PipelineResult:
    """judge: use the Observer's LLM support judge (default: same as `explain`).
    audit_rate: random audit sample rate for auto-tier sets (default: config; 0 disables)."""
    from .agents.fraud import run_fraud
    from .agents.reconciler import run_reconciler
    from .vendor_memory import get_memory

    t0 = time.perf_counter()
    run_id = None
    log = lambda *a, **k: None  # noqa: E731
    if save:
        from .audit import log_event
        from .store import create_run
        run_id = create_run(set_id, config=_config(contract_method, observer))
        log = lambda actor, event, payload: log_event(actor, event, payload, run_id=run_id, set_id=set_id)  # noqa: E731

    try:
        return _run(set_id, source, contract_method, memory, explain, save, register, refresh, run_id, log, t0,
                    run_reconciler, run_fraud, get_memory, observer, explain if judge is None else judge,
                    audit_rate)
    except Exception as e:
        if save:  # leave a 'failed' run + audit event instead of a run stuck in 'running'
            from .store import finish_run
            err = {"error": f"{type(e).__name__}: {e}"[:2000]}
            finish_run(run_id, "failed", err, int((time.perf_counter() - t0) * 1000))
            log("supervisor", "run_failed", err)
        raise


def _config(contract_method: str, observer: bool) -> str:
    return "topk" if contract_method == "topk" else ("full" if observer else "no_observer")


def _run(set_id, source, contract_method, memory, explain, save, register, refresh, run_id, log, t0,
         run_reconciler, run_fraud, get_memory, observer, judge, audit_rate) -> PipelineResult:
    x, terms, contract_cc = load_inputs(set_id, source, contract_method, refresh)
    log("extractor", "extraction_done", {"citations": x.citation_check, "injection_hits": len(x.injection_hits)})
    log("contract_agent", "terms_ready", {"vendor_id": terms.vendor_id, "method": contract_method,
                                          "rates": len(terms.rates), "citations": contract_cc})

    rec = run_reconciler(x, terms, explain=explain)
    log("reconciler", "reconciled", {"findings": [f.check_name for f in rec.findings]})

    memory = memory or get_memory("db" if save else "json")
    fr = run_fraud(x, memory, explain=explain)
    log("fraud", "fraud_checked", {"signals": [f.check_name for f in fr.findings]})

    obs = None
    if observer:
        from .agents.observer import run_observer
        from .parsing import load_set
        obs = run_observer(set_id, terms.vendor_id, rec.findings + fr.findings, load_set(set_id), memory,
                           use_llm=judge)
        log("observer", "verified", {"verified": obs.verified, "unverified": obs.unverified,
                                     "rejected": obs.rejected, "judged": obs.judged, "notes": obs.notes})

    res = PipelineResult(set_id=set_id, vendor_id=terms.vendor_id, source=source, contract_method=contract_method,
                         run_id=run_id, extraction_citations=x.citation_check, contract_citations=contract_cc,
                         reconciler=rec, fraud=fr, observer=obs, config=_config(contract_method, observer))
    res.risk = assess(res.findings, set_id, invoice_total=x.invoice.total.value, extraction_check=x.citation_check,
                      audit_rate=audit_rate)
    res.preliminary_route = res.risk.route
    log("risk", "assessed", {"score": res.risk.score, "tier": res.risk.tier, "overrides": res.risk.overrides,
                             "components": res.risk.components})
    res.latency_ms = int((time.perf_counter() - t0) * 1000)

    if save:
        from .store import finish_run, save_findings
        save_findings(run_id, set_id, res.findings)
        # auto tier = cleared by the system; review/escalate wait for a human decision (step 11)
        finish_run(run_id, "done", res.model_dump(exclude={"reconciler": {"findings"}, "fraud": {"findings"}}),
                   res.latency_ms, decision="cleared" if res.risk.tier == "auto" else None,
                   risk_score=res.risk.score, tier=res.risk.tier)
        log("supervisor", "run_finished", {"route": res.preliminary_route, "tier": res.risk.tier,
                                           "findings": len(res.findings)})
        if register:
            inv = x.invoice
            memory.record_invoice(set_id=set_id, vendor_id=terms.vendor_id, invoice_number=inv.invoice_number.value,
                                  invoice_date=inv.invoice_date.value, total=inv.total.value,
                                  bank_account=inv.bank_account.value)
    return res
