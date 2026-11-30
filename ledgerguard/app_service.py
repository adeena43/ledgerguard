"""Queries and actions behind the Streamlit UI (kept out of the pages so they stay thin and testable)."""
from __future__ import annotations

import json
from typing import Any, Callable

from .config import settings
from .db import fetch_all, fetch_one


# ------------------------------------------------------------------ sets
def list_sets() -> list[dict[str, Any]]:
    """Uploaded sets (newest first) followed by the synthetic benchmark sets."""
    rows = fetch_all("select set_id, vendor_id, split, source, meta, created_at from document_sets "
                     "order by (source = 'uploaded') desc, created_at desc, set_id")
    return rows


def set_files(set_id: str) -> dict[str, Any]:
    from .parsing import DOC_FILES
    folder = settings.docs_dir / set_id
    return {d: folder / f for d, f in DOC_FILES.items()}


# ------------------------------------------------------------------ runs
def counts() -> dict[str, int]:
    r = fetch_one("""select count(*) as runs,
                       count(*) filter (where status='paused')  as paused,
                       count(*) filter (where status='done')    as done,
                       count(*) filter (where status='failed')  as failed,
                       count(*) filter (where status='running') as running,
                       count(*) filter (where decision='cleared')  as cleared,
                       count(*) filter (where decision='approved') as approved,
                       count(*) filter (where decision='rejected') as rejected
                     from runs""")
    s = fetch_one("select count(*) as sets, count(*) filter (where source='uploaded') as uploaded from document_sets")
    return {**r, **s}


def recent_runs(limit: int = 100, status: str | None = None, set_filter: str = "") -> list[dict[str, Any]]:
    sql = ("select * "      # every column: works before and after migration 005 (plan, tokens, cost)
           "from runs where (%(status)s::text is null or status = %(status)s) and set_id ilike %(f)s "
           "order by started_at desc limit %(lim)s")
    return fetch_all(sql, {"status": status, "f": f"%{set_filter}%", "lim": limit})


def run_row(run_id: str) -> dict[str, Any] | None:
    return fetch_one("select * from runs where run_id=%s", (run_id,))


def run_findings(run_id: str) -> list[dict[str, Any]]:
    return fetch_all("select check_name, severity, message, expected, actual, evidence, verification "
                     "from findings where run_id=%s order by id", (run_id,))


def run_approvals(run_id: str) -> list[dict[str, Any]]:
    return fetch_all("select approval_id, action, approver, role, decision, reason, created_at from approvals "
                     "where run_id=%s order by created_at", (run_id,))


def run_actions(run_id: str) -> list[dict[str, Any]]:
    return fetch_all("select id, action, status, detail, approval_id, created_at from simulated_actions "
                     "where run_id=%s order by id", (run_id,))


def email_draft(approval_id: str) -> str | None:
    p = settings.data_dir / "outbox" / "emails" / f"{approval_id}.eml"
    return p.read_text(encoding="utf-8") if p.exists() else None


def run_events(run_id: str) -> list[dict[str, Any]]:
    return fetch_all("select ts, actor, event, payload from audit_log where run_id=%s order by ts, id", (run_id,))


def paused_runs() -> list[dict[str, Any]]:
    return fetch_all("select r.run_id, r.set_id, r.risk_score, r.tier, r.started_at, d.source "
                     "from runs r left join document_sets d on d.set_id = r.set_id "
                     "where r.status='paused' order by r.started_at")


# ------------------------------------------------------------------ audit (graph) actions
def disputes(vendor_id: str) -> list[dict]:
    """Vendor memory: dispute history (seeded history + outcomes written by reviewers' decisions)."""
    return fetch_all("select * from vendor_disputes where vendor_id=%s order by recorded_at desc", (vendor_id,))


def resume_traces(run_id: str) -> list[dict]:
    """LangSmith trace ids of the human-decision resumes of a run (audit_log 'resume_trace' events)."""
    return fetch_all("select ts, payload->>'trace_id' as trace_id from audit_log where run_id=%s "
                     "and event='resume_trace' order by ts", (run_id,))


def run_audit(set_id: str, options: dict, on_step: Callable[[str, dict, float], None] | None = None) -> dict:
    """Run the LangGraph supervisor for a set, streaming node updates to on_step. Pauses at human approval."""
    from .graph import audit_set_stream, checkpointer
    with checkpointer("postgres") as saver:
        out = audit_set_stream(set_id, saver=saver, on_step=on_step, **options)
    vendor = out.get("vendor_id") or options.get("vendor_id")
    if vendor:
        from .ingest import attach_vendor
        attach_vendor(set_id, vendor)
    return out


def approval_request(run_id: str) -> dict | None:
    from .graph import checkpointer, pending_request
    with checkpointer("postgres") as saver:
        return pending_request(run_id, saver=saver)


class DecisionInProgress(RuntimeError):
    pass


def decide(run_id: str, decision: str, approver: str, role: str, reason: str) -> dict:
    """Resume a paused audit with a human decision. A Postgres advisory lock per run makes sure two clicks (or two
    reviewers) can never resume the same run at the same time; the second one gets DecisionInProgress, and after
    the first finishes the run is no longer paused (resume_audit raises ValueError 'not waiting')."""
    from .db import get_conn
    from .graph import checkpointer, resume_audit
    with get_conn() as lock:
        if not lock.execute("select pg_try_advisory_lock(hashtext(%s)) as ok", (run_id,)).fetchone()["ok"]:
            raise DecisionInProgress("a decision for this run is already being processed - wait a few seconds")
        try:
            with checkpointer("postgres") as saver:
                return resume_audit(run_id, {"decision": decision, "approver": approver, "role": role,
                                             "reason": reason}, saver=saver)
        finally:
            lock.execute("select pg_advisory_unlock(hashtext(%s))", (run_id,))


# ------------------------------------------------------------------ vendors + contracts
def vendors() -> list[dict[str, Any]]:
    return fetch_all("""select v.vendor_id, v.name, v.email,
                          (select b.bank_name || ' ' || b.account_number from vendor_bank_history b
                            where b.vendor_id = v.vendor_id and b.valid_to is null and b.verified
                            order by b.valid_from desc limit 1) as current_account,
                          (select count(*) from contracts c where c.vendor_id = v.vendor_id) as contracts
                        from vendors v order by v.vendor_id""")


def bank_history(vendor_id: str) -> list[dict[str, Any]]:
    return fetch_all("select bank_name, account_number, valid_from, valid_to, recorded_at, source, verified "
                     "from vendor_bank_history where vendor_id=%s order by valid_from", (vendor_id,))


def contracts(vendor_id: str | None = None) -> list[dict[str, Any]]:
    return fetch_all("""select k.contract_id, k.vendor_id, k.doc_type, k.parent_contract_id, k.effective_from,
                          k.effective_to, count(c.id) as chunks, count(c.embedding) as embedded
                        from contracts k left join contract_chunks c on c.contract_id = k.contract_id
                        where (%(v)s::text is null or k.vendor_id = %(v)s)
                        group by 1,2,3,4,5,6 order by k.vendor_id, k.effective_from""", {"v": vendor_id})


def as_json(v: Any) -> Any:
    if isinstance(v, str):
        try:
            return json.loads(v)
        except ValueError:
            return v
    return v


# ------------------------------------------------------------------ monitoring (from the database)
def monitoring(days: int = 7) -> dict[str, Any]:
    p = (days,)
    since = "now() - make_interval(days => %s)"
    return {
        "per_day": fetch_all(f"select started_at::date as day, count(*) as runs, "
                             f"count(*) filter (where status='failed') as failed, "
                             f"count(*) filter (where decision='cleared') as auto_cleared, "
                             f"count(*) filter (where tier in ('review','escalate')) as to_humans "
                             f"from runs where started_at > {since} group by 1 order by 1", p),
        "tiers": fetch_all(f"select coalesce(tier,'(none)') as tier, count(*) as runs from runs "
                           f"where started_at > {since} group by 1 order by 2 desc", p),
        "decisions": fetch_all(f"select coalesce(decision,'(open)') as decision, count(*) as runs from runs "
                               f"where started_at > {since} group by 1 order by 2 desc", p),
        "findings": fetch_all(f"select f.check_name, count(*) as findings, "
                              f"count(*) filter (where f.verification='rejected') as rejected_by_observer "
                              f"from findings f join runs r on r.run_id=f.run_id where r.started_at > {since} "
                              f"and f.severity <> 'info' group by 1 order by 2 desc", p),
        "actions": fetch_all(f"select action, status, count(*) as n from simulated_actions "
                             f"where created_at > {since} group by 1,2 order by 1,2", p),
        "approvers": fetch_all(f"select role, decision, count(*) as n from approvals where created_at > {since} "
                               f"group by 1,2 order by 1,2", p),
        "latency": fetch_one(f"select round(avg(latency_ms)) as avg_ms, "
                             f"round(percentile_cont(0.95) within group (order by latency_ms)::numeric) as p95_ms "
                             f"from runs where latency_ms is not null and started_at > {since}", p),
    }


def mark_stale_runs(minutes: int = 30) -> int:
    from .store import mark_stale_runs as _m
    return _m(minutes)
