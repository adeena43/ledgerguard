"""SIMULATED ACTIONS behind the MCP server (proposal Objective 7, governance section 12).

Every action REQUIRES a matching human (or auto-tier) approval record in `approvals`, checked here in code,
independently of the agents. The caller only passes ids; amount, payee account and e-mail address come from
the database (approved amount + VERIFIED vendor account on record), never from the caller or the invoice,
so an injected instruction cannot redirect money. Nothing real happens: a payment file, an e-mail draft and a
ledger row are written to data/outbox/, and every attempt (executed or refused) goes to simulated_actions +
audit_log. A partial unique index makes a second execution for the same approval impossible (no double pay).
"""
from __future__ import annotations

import csv
import json
import re
from datetime import datetime, timezone
from typing import Any

from .config import settings

ROLE_RANK = {"system_auto": 0, "reviewer": 1, "senior": 2}
NEEDED_ROLE = {"auto": "system_auto", "review": "reviewer", "escalate": "senior"}
DECISION_FOR = {"release_payment": "approved", "hold_payment": "rejected"}
_UUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
OUTBOX = settings.data_dir / "outbox"


# ------------------------------------------------------------------ the rules (pure, unit-tested)
def check_approval(row: dict | None, run_id: str, action: str) -> str | None:
    """None if `row` (approval joined with its run) authorises `action` on `run_id`, else the refusal reason."""
    if row is None:
        return "no approval record with this id"
    if str(row["run_id"]) != run_id:
        return "the approval belongs to a different run"
    if row.get("run_status") == "failed":
        return "the audit run failed; nothing may be executed"
    tier = row.get("tier")
    if tier not in NEEDED_ROLE:
        return "the run has no risk tier yet (audit not finished)"
    need, role = NEEDED_ROLE[tier], row.get("role", "")
    if ROLE_RANK.get(role, -1) < ROLE_RANK[need]:
        return f"approval by '{role}' is not enough for a {tier} case (needs {need})"
    if role == "system_auto" and tier != "auto":
        return "automatic approvals are only valid for auto-tier runs"
    if action in DECISION_FOR:
        if row.get("action") != action or row.get("decision") != DECISION_FOR[action]:
            return (f"the approval is '{row.get('decision')}/{row.get('action')}', which does not authorise "
                    f"{action}")
        if action == "release_payment" and row.get("amount") is None:
            return "the approval has no approved amount"
    if not row.get("vendor_id"):
        return "the approval has no vendor"
    return None


def mask(account: str | None) -> str:
    a = re.sub(r"\s+", "", account or "")
    return f"****{a[-4:]}" if len(a) > 4 else "****"


# ------------------------------------------------------------------ DB helpers
def _approval_row(approval_id: str) -> dict | None:
    from .db import fetch_one
    return fetch_one("select a.*, r.tier, r.status as run_status from approvals a join runs r on r.run_id = a.run_id "
                     "where a.approval_id = %s", (approval_id,))


PAYMENT_ACTIONS = ("release_payment", "hold_payment")


def _already_done(approval_id: str, action: str, run_id: str | None = None) -> bool:
    """True if this approval already executed `action` - or, for payment actions, if the RUN already has an
    executed release/hold (whatever approval it came from): one payment decision per run, never two."""
    from .db import fetch_one
    if fetch_one("select 1 as x from simulated_actions where approval_id=%s and action=%s and status='executed'",
                 (approval_id, action)):
        return True
    if run_id:
        acts = PAYMENT_ACTIONS if action in PAYMENT_ACTIONS else (action,)
        return bool(fetch_one("select 1 as x from simulated_actions where run_id=%s and status='executed' "
                              "and action = any(%s)", (run_id, list(acts))))
    return False


def _verified_account(vendor_id: str) -> dict | None:
    from .db import fetch_one
    return fetch_one("select bank_name, account_number, valid_from from vendor_bank_history where vendor_id=%s "
                     "and verified and valid_from <= current_date and (valid_to is null or valid_to >= current_date) "
                     "order by valid_from desc limit 1", (vendor_id,))


def _record(action: str, status: str, detail: dict, run_id: str | None, approval_id: str | None,
            set_id: str | None) -> int | None:
    """simulated_actions row + audit_log event. Returns the action id (None for refusals without a valid id)."""
    from .audit import log_event
    from .db import fetch_one
    ok_ids = approval_id if approval_id and _UUID.match(approval_id) and _approval_row(approval_id) else None
    rid = run_id if run_id and _UUID.match(run_id) else None
    row = fetch_one("insert into simulated_actions (approval_id, run_id, set_id, action, status, detail) "
                    "values (%s,%s,%s,%s,%s,%s::jsonb) returning id",
                    (ok_ids, rid, set_id, action, status, json.dumps(detail, default=str)))
    log_event("mcp", f"action_{status}", {"action": action, **detail}, run_id=rid, set_id=set_id)
    return row["id"] if row else None


def _ledger(action: str, status: str, row: dict, extra: dict | None = None) -> None:
    """Append to data/outbox/ap_ledger.csv (stands in for the AP spreadsheet)."""
    OUTBOX.mkdir(parents=True, exist_ok=True)
    path = OUTBOX / "ap_ledger.csv"
    new = not path.exists()
    with path.open("a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["timestamp", "action", "status", "set_id", "vendor_id", "invoice_number", "amount",
                        "approver", "role", "approval_id", "note"])
        w.writerow([datetime.now(timezone.utc).isoformat(timespec="seconds"), action, status, row.get("set_id"),
                    row.get("vendor_id"), row.get("invoice_number"), row.get("amount"), row.get("approver"),
                    row.get("role"), row.get("approval_id"), (extra or {}).get("note", "")])


def _refuse(action: str, run_id: str, approval_id: str, reason: str, caller: str) -> dict:
    _record(action, "refused", {"reason": reason, "caller": caller}, run_id, approval_id, None)
    return {"status": "refused", "action": action, "reason": reason}


def _validate_ids(run_id: str, approval_id: str) -> str | None:
    if not _UUID.match(run_id or ""):
        return "run_id is not a valid id"
    if not _UUID.match(approval_id or ""):
        return "approval_id is not a valid id"
    return None


def _register_invoice(row: dict, status: str) -> None:
    """Processed invoices go into vendor memory, so a re-submission is caught as a duplicate."""
    from .db import execute
    execute("insert into invoices_seen (set_id, vendor_id, invoice_number, total, status) values (%s,%s,%s,%s,%s)",
            (row.get("set_id"), row.get("vendor_id"), row.get("invoice_number"), row.get("amount"), status))


# ------------------------------------------------------------------ actions (MCP tools)
def release_payment(run_id: str, approval_id: str, caller: str = "unknown") -> dict:
    act = "release_payment"
    why = _validate_ids(run_id, approval_id)
    row = None if why else _approval_row(approval_id)
    why = why or check_approval(row, run_id, act)
    if not why and _already_done(approval_id, act, run_id):
        why = "already executed for this approval / run (no double payment)"
    acct = None if why else _verified_account(row["vendor_id"])
    if not why and not acct:
        why = f"no verified bank account on record for {row['vendor_id']}"
    if why:
        return _refuse(act, run_id, approval_id, why, caller)
    ref = f"PAY-{approval_id[:8].upper()}"
    detail = {"payment_ref": ref, "vendor_id": row["vendor_id"], "invoice_number": row["invoice_number"],
              "amount": float(row["amount"]), "currency": "USD", "pay_to_bank": acct["bank_name"],
              "pay_to_account": mask(acct["account_number"]), "approver": row["approver"], "role": row["role"],
              "caller": caller}
    try:
        aid = _record(act, "executed", detail, run_id, approval_id, row["set_id"])
    except Exception as e:  # noqa: BLE001  unique index: a concurrent call already executed it
        return _refuse(act, run_id, approval_id, f"already executed ({type(e).__name__})", caller)
    (OUTBOX / "payments").mkdir(parents=True, exist_ok=True)
    (OUTBOX / "payments" / f"{ref}.json").write_text(json.dumps(
        {**detail, "pay_to_account": acct["account_number"], "approval_id": approval_id, "run_id": run_id,
         "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
         "note": "SIMULATED payment instruction - nothing was sent to a bank"}, indent=2, default=str), encoding="utf-8")
    _register_invoice(row, "cleared")
    _ledger(act, "executed", row)
    return {"status": "executed", "action": act, "action_id": aid, "detail": detail}


def hold_payment(run_id: str, approval_id: str, caller: str = "unknown") -> dict:
    act = "hold_payment"
    why = _validate_ids(run_id, approval_id)
    row = None if why else _approval_row(approval_id)
    why = why or check_approval(row, run_id, act)
    if not why and _already_done(approval_id, act, run_id):
        why = "already executed for this approval / run"
    if why:
        return _refuse(act, run_id, approval_id, why, caller)
    detail = {"vendor_id": row["vendor_id"], "invoice_number": row["invoice_number"], "amount":
              None if row.get("amount") is None else float(row["amount"]), "reason": row.get("reason"),
              "approver": row["approver"], "role": row["role"], "caller": caller}
    try:
        aid = _record(act, "executed", detail, run_id, approval_id, row["set_id"])
    except Exception as e:  # noqa: BLE001
        return _refuse(act, run_id, approval_id, f"already executed ({type(e).__name__})", caller)
    _register_invoice(row, "rejected")
    _ledger(act, "executed", row)
    return {"status": "executed", "action": act, "action_id": aid, "detail": detail}


def notify_vendor(run_id: str, approval_id: str, note: str = "", caller: str = "unknown") -> dict:
    """Draft (not send) an e-mail to the vendor's address ON RECORD about the decision."""
    act = "notify_vendor"
    from .db import fetch_all, fetch_one
    why = _validate_ids(run_id, approval_id)
    row = None if why else _approval_row(approval_id)
    why = why or check_approval(row, run_id, act)
    if not why and _already_done(approval_id, act, run_id):
        why = "vendor already notified for this run"
    vendor = None if why else fetch_one("select name, email from vendors where vendor_id=%s", (row["vendor_id"],))
    if not why and not (vendor and vendor.get("email")):
        why = f"no e-mail address on record for {row['vendor_id']}"
    if why:
        return _refuse(act, run_id, approval_id, why, caller)
    issues = fetch_all("select check_name, message from findings where run_id=%s and severity in ('medium','high') "
                       "and check_name <> 'prompt_injection' order by id", (run_id,))
    released = row["decision"] == "approved"
    subject = f"Invoice {row['invoice_number']}: payment {'released' if released else 'on hold'}"
    lines = [f"Dear {vendor['name']},", "",
             (f"Invoice {row['invoice_number']} has been approved for payment." if released else
              f"Payment of invoice {row['invoice_number']} is on hold. Please review the points below and send a "
              "corrected invoice or supporting documents.")]
    if not released and issues:
        lines += [""] + [f"- {i['message']}" for i in issues[:10]]
    clean_note = re.sub(r"[\r\n]+", " ", note or "").strip()[:500]
    if clean_note:
        lines += ["", f"Note from accounts payable: {clean_note}"]
    lines += ["", "Kind regards,", "Accounts Payable, Kestrel Retail Group"]
    (OUTBOX / "emails").mkdir(parents=True, exist_ok=True)
    path = OUTBOX / "emails" / f"{approval_id}.eml"
    path.write_text(f"To: {vendor['email']}\nSubject: {subject}\nX-LedgerGuard: SIMULATED - not sent\n\n"
                    + "\n".join(lines) + "\n", encoding="utf-8")
    detail = {"to": vendor["email"], "subject": subject, "issues": len(issues), "draft": f"outbox/emails/{path.name}",
              "caller": caller}
    try:
        aid = _record(act, "executed", detail, run_id, approval_id, row["set_id"])
    except Exception as e:  # noqa: BLE001
        return _refuse(act, run_id, approval_id, f"already executed ({type(e).__name__})", caller)
    _ledger(act, "executed", row, {"note": subject})
    return {"status": "executed", "action": act, "action_id": aid, "detail": detail}


# ------------------------------------------------------------------ read-only tools
def pending_approvals() -> list[dict]:
    from .db import fetch_all
    rows = fetch_all("select run_id, set_id, risk_score, tier, started_at from runs where status='paused' "
                     "order by started_at")
    return [{**r, "run_id": str(r["run_id"]), "started_at": str(r["started_at"])} for r in rows]


def run_summary(run_id: str) -> dict:
    from .db import fetch_all, fetch_one
    if not _UUID.match(run_id or ""):
        return {"error": "run_id is not a valid id"}
    run = fetch_one("select run_id, set_id, status, risk_score, tier, decision, started_at, finished_at from runs "
                    "where run_id=%s", (run_id,))
    if not run:
        return {"error": "no such run"}
    f = fetch_all("select check_name, severity, verification, message from findings where run_id=%s order by id",
                  (run_id,))
    a = fetch_all("select approval_id, action, decision, approver, role, reason, created_at from approvals "
                  "where run_id=%s order by created_at", (run_id,))
    s = fetch_all("select action, status, detail, created_at from simulated_actions where run_id=%s order by id",
                  (run_id,))
    return json.loads(json.dumps({"run": run, "findings": f, "approvals": a, "actions": s}, default=str))


def vendor_profile(vendor_id: str) -> dict:
    from .db import fetch_all, fetch_one
    v = fetch_one("select vendor_id, name, email from vendors where vendor_id=%s", (vendor_id,))
    if not v:
        return {"error": "no such vendor"}
    banks = fetch_all("select bank_name, account_number, valid_from, valid_to, source, verified from "
                      "vendor_bank_history where vendor_id=%s order by valid_from", (vendor_id,))
    disputes = fetch_all("select issue_type, outcome, decided_at from vendor_disputes where vendor_id=%s", (vendor_id,))
    for b in banks:
        b["account_number"] = mask(b["account_number"])     # never expose full account numbers to a client
    return json.loads(json.dumps({"vendor": v, "bank_history": banks, "disputes": disputes}, default=str))


TOOLS = {"release_payment": release_payment, "hold_payment": hold_payment, "notify_vendor": notify_vendor}
