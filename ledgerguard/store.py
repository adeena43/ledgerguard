"""Persist pipeline results into the Step-2 tables: runs, findings, audit_log."""
from __future__ import annotations

import json
from typing import Any

from .audit import log_event
from .db import execute, fetch_one
from .schemas import Finding


def create_run(set_id: str, config: str = "full") -> str:
    row = fetch_one("insert into runs (set_id, config) values (%s, %s) returning run_id", (set_id, config))
    run_id = str(row["run_id"])
    log_event("supervisor", "run_started", {"config": config}, run_id=run_id, set_id=set_id)
    return run_id


def save_findings(run_id: str, set_id: str, findings: list[Finding]) -> None:
    for f in findings:
        execute(
            "insert into findings (run_id, set_id, check_name, severity, message, expected, actual, evidence, "
            "verification) values (%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s)",
            (run_id, set_id, f.check_name, f.severity, f.explanation or f.message, f.expected, f.actual,
             json.dumps([e.model_dump() for e in f.evidence]), f.verification))


def set_status(run_id: str, status: str, risk_score: int | None = None, tier: str | None = None) -> None:
    execute("update runs set status=%s, risk_score=coalesce(%s, risk_score), tier=coalesce(%s, tier) "
            "where run_id=%s", (status, risk_score, tier, run_id))


def record_approval(run_id: str, set_id: str, action: str, approver: str, role: str, decision: str,
                    reason: str | None = None, vendor_id: str | None = None, invoice_number: str | None = None,
                    amount: float | None = None) -> str:
    """vendor_id / invoice_number / amount record WHAT was approved; the MCP action server pays exactly this."""
    row = fetch_one("insert into approvals (run_id, set_id, action, approver, role, decision, reason, vendor_id, "
                    "invoice_number, amount) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) returning approval_id",
                    (run_id, set_id, action, approver, role, decision, reason, vendor_id, invoice_number, amount))
    return str(row["approval_id"])


def paused_runs() -> list[dict]:
    from .db import fetch_all
    return fetch_all("select run_id, set_id, risk_score, tier, started_at from runs where status='paused' "
                     "order by started_at")


def finish_run(run_id: str, status: str, result: dict[str, Any], latency_ms: int | None,
               decision: str | None = None, risk_score: int | None = None, tier: str | None = None) -> None:
    execute("update runs set status=%s, result=%s::jsonb, latency_ms=%s, decision=%s, risk_score=%s, tier=%s, "
            "finished_at=now() where run_id=%s",
            (status, json.dumps(result, default=str), latency_ms, decision, risk_score, tier, run_id))


def mark_stale_runs(minutes: int = 30) -> int:
    """Runs stuck in 'running' (process killed, network dropped mid-audit) -> 'failed', so dashboards are honest."""
    from .db import fetch_all
    rows = fetch_all("update runs set status='failed', finished_at=now(), "
                     "result=coalesce(result, '{}'::jsonb) || jsonb_build_object('error', "
                     "'abandoned: no progress for more than ' || %s || ' minutes') "
                     "where status='running' and started_at < now() - make_interval(mins => %s) returning run_id, set_id",
                     (minutes, minutes))
    for r in rows:
        log_event("maintenance", "run_marked_stale", {"minutes": minutes}, run_id=str(r["run_id"]), set_id=r["set_id"])
    return len(rows)


# ------------------------------------------------------------------ vendor memory, updated by reviewers
def dispute_rows(findings: list[dict], decision: str) -> list[tuple[str, str]]:
    """(issue_type, outcome) to remember from a human decision. A rejected invoice UPHOLDS its findings as a dispute
    against the vendor; an invoice approved despite findings records them as a dispute the reviewer REJECTED.
    Only real issues count: info-level context and findings the Observer rejected are not remembered."""
    outcome = "upheld" if decision == "rejected" else "rejected"
    seen: list[str] = []
    for f in findings:
        name = f.get("check_name")
        if (f.get("severity") in ("high", "medium", "low") and f.get("verification") != "rejected"
                and name and name not in seen):
            seen.append(name)
    return [(name, outcome) for name in seen]


def record_review_outcome(run_id: str, vendor_id: str, invoice_number: str | None, decision: str,
                          approver: str, reason: str | None, findings: list[dict]) -> int:
    """Write a reviewer's decision into vendor memory (vendor_disputes). The Fraud agent reads it on the vendor's next
    invoices ('dispute_history'). Idempotent per run + issue. Returns rows written (0 for unregistered vendors)."""
    rows = dispute_rows(findings, decision)
    if not rows or not vendor_id:
        return 0
    n = 0
    for issue, outcome in rows:
        try:
            execute("insert into vendor_disputes (vendor_id, invoice_number, issue_type, outcome, decided_at, notes, "
                    "run_id, decided_by) values (%s,%s,%s,%s,current_date,%s,%s,%s) "
                    "on conflict (run_id, issue_type) where run_id is not null do nothing",
                    (vendor_id, invoice_number, issue, outcome, (reason or "")[:500], run_id, approver))
            n += 1
        except Exception:  # noqa: BLE001   unregistered vendor (foreign key) or migration 005 missing
            return n
    log_event("supervisor", "vendor_memory_updated", {"vendor_id": vendor_id, "issues": [r[0] for r in rows],
                                                      "outcome": rows[0][1], "by": approver},
              run_id=run_id)
    return n
