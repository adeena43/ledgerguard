"""FRAUD AGENT (proposal Objective 5 + Security, build step 8).

Uses time-aware vendor memory to raise fraud signals: changed bank details, look-alike vendor names,
duplicate invoice numbers, prompt-injection attempts, plus context (recent bank change, past disputes).

  * Detection is deterministic (ledgerguard/fraud_checks.py, unit-tested in tests/).
  * Vendor memory is read-only here (ledgerguard/vendor_memory.py): Supabase, or vendors.json offline.
  * The LLM only explains the signals (ledgerguard/explain.py); it never sees raw document text.
"""
from __future__ import annotations

import time


from ..observability import step
from ..fraud_checks import CHECKS, fraud_checks
from ..schemas import AgentReport, Extraction
from ..vendor_memory import VendorMemory, get_memory
from .reconciler import SEV_ORDER


@step("fraud_agent")
def run_fraud(x: Extraction, memory: VendorMemory | None = None, explain: bool = True,
              fast: bool = True) -> AgentReport:
    t0 = time.perf_counter()
    memory = memory or get_memory("db")
    findings = sorted(fraud_checks(x, memory), key=lambda f: SEV_ORDER.get(f.severity, 9))
    for i, f in enumerate(findings, 1):
        f.finding_id = f"F{i}"
    report = AgentReport(agent="fraud", set_id=x.set_id, vendor_id=x.purchase_order.vendor_id.value,
                         findings=findings, checks_run=list(CHECKS))
    if explain:
        from ..explain import explain as _explain
        report.summary, report.llm_used = _explain("Fraud Agent", x.set_id, findings, CHECKS, fast=fast)
    else:
        report.summary = (f"{len(findings)} signal(s): " + ", ".join(f.check_name for f in findings)
                          if findings else f"No fraud signals from {len(CHECKS)} checks.")
    report.latency_ms = int((time.perf_counter() - t0) * 1000)
    return report
