"""RECONCILER AGENT (proposal Objective 4, build step 7).

Three-way match + contract compliance:  purchase order  <->  goods receipt  <->  invoice  <->  contract terms.

  * Detection is 100% deterministic Python (ledgerguard/checks.py, unit-tested in tests/).
  * The LLM only writes plain-language explanations of the findings code produced (ledgerguard/explain.py).
  * No tools, no database access: input = Extraction (Extractor agent) + ContractTerms (Contract agent).
"""
from __future__ import annotations

import time


from ..observability import step
from ..checks import CHECKS, reconcile
from ..schemas import AgentReport, ContractTerms, Extraction

SEV_ORDER = {"high": 0, "medium": 1, "low": 2, "info": 3}


@step("reconciler_agent")
def run_reconciler(x: Extraction, terms: ContractTerms, explain: bool = True, fast: bool = True) -> AgentReport:
    t0 = time.perf_counter()
    findings = sorted(reconcile(x, terms), key=lambda f: SEV_ORDER.get(f.severity, 9))
    for i, f in enumerate(findings, 1):
        f.finding_id = f"R{i}"
    report = AgentReport(agent="reconciler", set_id=x.set_id, vendor_id=terms.vendor_id,
                         findings=findings, checks_run=list(CHECKS))
    if explain:
        from ..explain import explain as _explain  # lazy: keeps checks usable without the LLM stack
        report.summary, report.llm_used = _explain("Reconciler", x.set_id, findings, CHECKS, fast=fast)
    else:
        report.summary = (f"{len(findings)} finding(s): " + ", ".join(f.check_name for f in findings)
                          if findings else f"No issues found by {len(CHECKS)} checks.")
    report.latency_ms = int((time.perf_counter() - t0) * 1000)
    return report
