"""SUPERVISOR AGENT: LangGraph graph with human-in-the-loop approval (proposal Objectives 1 + 6, build step 11).

    START -> supervisor -> extract -> supervisor -> contract -> supervisor -> reconcile -> supervisor -> fraud
          -> supervisor -> observe -> supervisor -> assess_risk -> supervisor
          -> (auto tier)        act -> supervisor -> finalize -> END
          -> (review/escalate)  request_approval -> human_approval [interrupt() = PAUSE] -> supervisor
                                -> act -> supervisor -> finalize -> END

* act: executes the decision through the MCP action server (release_payment, or hold_payment + notify_vendor).
  The server re-checks the approval record itself, so an agent can never pay without a matching approval.

* The supervisor node plans the audit: right after extraction it chooses a LIGHT or FULL audit path
  (ledgerguard/planner.py: full = + LLM support judge + LLM explanations for high-value invoices, unknown vendors,
  unverified bank accounts, injected text), and after every step it decides the next one from the state (skips
  disabled optional agents, stops on errors, picks the approval path from the risk tier).
* Every audit / resume is metered (ledgerguard/usage.py): machine time, LLM calls, tokens and cost are added to the
  run, so cost per invoice and latency can be reported (Objective 8).
* A human decision updates vendor memory (vendor_disputes): rejected -> its findings are upheld disputes the Fraud
  agent cites on the vendor's next invoices; approved despite findings -> recorded as rejected disputes.
* Every specialist is called through the agent management layer (ledgerguard/registry.py), in-process or
  over A2A (AGENT_TRANSPORT=a2a).
* human_approval calls langgraph's interrupt(): the run PAUSES and its state is checkpointed (Postgres in
  Supabase, or in memory for tests). resume_audit() continues it later, even from another process.
  The approver's role must match the tier (review -> reviewer or senior, escalate -> senior); a wrong role
  is refused and the run pauses again. Every decision is written to the `approvals` table.
* LangSmith traces each run as "audit:<set_id>" when LANGSMITH_TRACING=true.
"""
from __future__ import annotations

import operator
import uuid
from contextlib import contextmanager
from typing import Annotated, Any, Iterator, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from .registry import AgentDisabled, registry

ROLE_RANK = {"system_auto": 0, "reviewer": 1, "senior": 2}
SPECIALISTS = ["extract", "contract", "reconcile", "fraud", "observe", "assess_risk", "act"]


class AuditState(TypedDict, total=False):
    set_id: str
    run_id: str
    options: dict
    next: str
    steps: Annotated[list[str], operator.add]
    skipped: list[str]
    vendor_id: str
    plan: dict
    extraction: dict
    terms: dict
    contract_check: dict
    contract_missing: str
    reconciler: dict
    fraud: dict
    observer: dict
    findings: list[dict]
    risk: dict
    approval_request: dict
    approval_error: str
    approval: dict
    decision: str
    actions: list
    status: str
    error: str


DEFAULT_OPTIONS = dict(source="live", contract_method="agent", explain=False, judge=False, observer=True,
                       plan="auto",      # auto (Supervisor decides light/full) | light | full
                       audit_rate=None, save=True, memory="db", transport=None, refresh=False,
                       vendor_id=None,   # vendor_id: set by the UI when the user picks the vendor of an upload
                       actions=True)     # run MCP actions after the decision (only when save=True)


# ------------------------------------------------------------------ helpers
def _call(state: AuditState, agent: str, payload: dict) -> dict:
    o = state["options"]
    return registry.invoke(agent, payload, run_id=state["run_id"] if o["save"] else None,
                           set_id=state["set_id"], save=o["save"], transport=o["transport"])


def _llm_step(state: AuditState, flag: str) -> bool:
    """explain / judge: on when the user turned it on, or when the Supervisor planned the FULL path (live runs only;
    offline gold runs never call an LLM)."""
    o = state["options"]
    planned = (state.get("plan") or {}).get("path") == "full" and o["source"] == "live"
    return bool(o.get(flag)) or planned


def _plan(state: AuditState) -> dict:
    from .planner import plan_audit
    from .vendor_memory import get_memory
    o = state["options"]
    try:
        memory = get_memory(o["memory"])
    except Exception:  # noqa: BLE001
        memory = None
    p = plan_audit(state["extraction"], state.get("vendor_id", ""), memory, o.get("plan", "auto"))
    _log(state, "audit_planned", p)
    if o["save"]:
        try:
            from .db import execute
            import json as _json
            execute("update runs set plan=%s, plan_reasons=%s::jsonb where run_id=%s",
                    (p["path"], _json.dumps(p["reasons"]), state["run_id"]))
        except Exception:  # noqa: BLE001   migration 005 not applied yet: the plan still works
            pass
    return p


def _log(state: AuditState, event: str, payload: dict) -> None:
    if state["options"]["save"]:
        from .audit import log_event
        log_event("supervisor", event, payload, run_id=state["run_id"], set_id=state["set_id"])


def _guard(step: str):
    """Agent errors become state['error'] so the supervisor can route to `fail` (no crash, run marked failed)."""
    def wrap(fn):
        def node(state: AuditState) -> dict:
            try:
                return {**fn(state), "steps": [step]}
            except Exception as e:  # noqa: BLE001
                return {"error": f"{step}: {type(e).__name__}: {str(e)[:400]}", "steps": [f"{step}:error"]}
        node.__name__ = fn.__name__
        return node
    return wrap


def _all_findings(state: AuditState) -> list[dict]:
    if "findings" in state:
        return state["findings"]
    return (state.get("reconciler", {}).get("findings", []) + state.get("fraud", {}).get("findings", []))


# ------------------------------------------------------------------ supervisor (planner / router)
def supervisor(state: AuditState) -> dict:
    o, skipped = state["options"], list(state.get("skipped", []))
    if state.get("error"):
        return {"next": "fail"}
    if "extraction" not in state:
        nxt = "extract"
    elif "plan" not in state:
        return {"plan": _plan(state), "next": "supervisor_again"}
    elif "terms" not in state:
        nxt = "contract"
    elif "reconciler" not in state:
        nxt = "reconcile"
    elif "fraud" not in state and "fraud_agent" not in skipped:
        if registry.is_available("fraud_agent"):
            nxt = "fraud"
        else:
            skipped.append("fraud_agent")
            return {"skipped": skipped, "next": "supervisor_again"}
    elif "observer" not in state and "observer" not in skipped:
        if not o["observer"]:
            skipped.append("observer")          # ablation switch, not an admin action
            return {"skipped": skipped, "next": "supervisor_again"}
        if registry.is_available("observer"):
            nxt = "observe"
        else:
            skipped.append("observer")
            return {"skipped": skipped, "next": "supervisor_again"}
    elif "risk" not in state:
        nxt = "assess_risk"
    elif state["risk"]["tier"] == "auto":
        nxt = "act" if "actions" not in state else "finalize"
    elif "approval" not in state:
        nxt = "human_approval" if "approval_request" in state else "request_approval"
    else:
        nxt = "act" if "actions" not in state else "finalize"
    return {"next": nxt}


def route(state: AuditState) -> str:
    return "supervisor" if state["next"] == "supervisor_again" else state["next"]


# ------------------------------------------------------------------ specialist steps
@_guard("extract")
def extract(state: AuditState) -> dict:
    o = state["options"]
    x = _call(state, "extractor", {"set_id": state["set_id"], "source": o["source"], "refresh": o["refresh"]})
    ex = x["extraction"]
    vendor = (o.get("vendor_id") or ex["purchase_order"]["vendor_id"]["value"]).strip()
    return {"extraction": ex, "vendor_id": vendor}


def _contract_gap(vendor_id: str) -> str | None:
    """Why the Contract agent cannot work for this vendor (unknown vendor / no indexed contract), or None."""
    from .db import fetch_one
    if not vendor_id:
        return "no vendor id could be identified on the purchase order"
    if not fetch_one("select 1 as x from vendors where vendor_id=%s", (vendor_id,)):
        return f"vendor {vendor_id} is not registered in the vendor master"
    if not fetch_one("select 1 as x from contract_chunks where vendor_id=%s limit 1", (vendor_id,)):
        return f"no contract is on file (indexed) for vendor {vendor_id}"
    return None


def empty_terms(vendor_id: str) -> dict:
    """Placeholder terms when there is no contract: no rates, no terms, no discount -> every price is unverified."""
    blank = {"value": "", "contract_id": "", "section_id": "", "page": 0, "quote": ""}
    return {"vendor_id": vendor_id, "base_contract_id": "(no contract on file)", "term_start": "", "term_end": "",
            "rates": [], "payment_terms": [], "discount_threshold_units": blank, "discount_pct": blank,
            "bank_change_rule": blank}


@_guard("contract")
def contract(state: AuditState) -> dict:
    o = state["options"]
    if o["source"] == "live" and o["memory"] == "db":
        gap = _contract_gap(state["vendor_id"])
        if gap:   # FAIL SAFE: continue without contract terms; the reconcile step raises missing_contract
            _log(state, "contract_missing", {"reason": gap})
            return {"terms": empty_terms(state["vendor_id"]), "contract_check": {"missing": gap},
                    "contract_missing": gap}
    r = _call(state, "contract_agent", {"vendor_id": state["vendor_id"], "method": o["contract_method"],
                                        "source": o["source"], "refresh": o["refresh"]})
    return {"terms": r["terms"], "contract_check": r.get("citation_check", {})}


@_guard("reconcile")
def reconcile(state: AuditState) -> dict:
    r = _call(state, "reconciler", {"extraction": state["extraction"], "terms": state["terms"],
                                    "explain": _llm_step(state, "explain")})
    rep = r["report"]
    if state.get("contract_missing"):
        po = state["extraction"]["purchase_order"]
        rep["findings"].append({
            "finding_id": "R-NC", "agent": "reconciler", "check_name": "missing_contract", "severity": "high",
            "message": f"No contract terms available: {state['contract_missing']}. Unit prices, payment terms and "
                       "discounts cannot be verified against a contract.",
            "actual": state["vendor_id"] or None,
            "evidence": [{"doc": "purchase_order", "page": po["vendor_id"]["page"], "quote": po["vendor_id"]["quote"]}],
            "verification": "pending"})
    return {"reconciler": rep}


@_guard("fraud")
def fraud(state: AuditState) -> dict:
    o = state["options"]
    r = _call(state, "fraud_agent", {"extraction": state["extraction"], "explain": _llm_step(state, "explain"),
                                     "memory": o["memory"]})
    return {"fraud": r["report"]}


@_guard("observe")
def observe(state: AuditState) -> dict:
    o = state["options"]
    r = _call(state, "observer", {"set_id": state["set_id"], "vendor_id": state["vendor_id"],
                                  "findings": _all_findings(state), "use_llm": _llm_step(state, "judge"),
                                  "memory": o["memory"]})
    return {"observer": r["report"], "findings": r["findings"]}


@_guard("assess_risk")
def assess_risk(state: AuditState) -> dict:
    inv = state["extraction"]["invoice"]
    r = _call(state, "risk_engine", {"findings": _all_findings(state), "set_id": state["set_id"],
                                     "invoice_total": inv["total"]["value"],
                                     "extraction_check": state["extraction"].get("citation_check", {}),
                                     "audit_rate": state["options"]["audit_rate"]})["assessment"]
    # an optional agent disabled by an administrator -> its checks did not run -> never auto-clear
    admin_off = [a for a in state.get("skipped", []) if not (a == "observer" and not state["options"]["observer"])]
    if admin_off:
        r["overrides"].append(f"agent(s) disabled: {', '.join(admin_off)}")
        if r["tier"] == "auto":
            r["tier"], r["required_role"] = "review", "reviewer"
    _log(state, "risk_assessed", {"score": r["score"], "tier": r["tier"], "overrides": r["overrides"]})
    if state["options"]["save"]:
        from .store import set_status
        set_status(state["run_id"], "running", r["score"], r["tier"])   # the MCP server checks the tier
    return {"risk": r}


# ------------------------------------------------------------------ human-in-the-loop
def request_approval(state: AuditState) -> dict:
    r, fs = state["risk"], _all_findings(state)
    req = {"run_id": state["run_id"], "set_id": state["set_id"], "vendor_id": state["vendor_id"],
           "invoice_number": state["extraction"]["invoice"]["invoice_number"]["value"],
           "invoice_total": state["extraction"]["invoice"]["total"]["value"],
           "score": r["score"], "tier": r["tier"], "required_role": r["required_role"], "overrides": r["overrides"],
           "findings": [{"id": f.get("finding_id"), "check": f["check_name"], "severity": f["severity"],
                         "verification": f.get("verification"), "message": f["message"]}
                        for f in fs if f["severity"] != "info"],
           "answer_with": {"decision": "approved | rejected", "approver": "name",
                           "role": "reviewer | senior", "reason": "text"}}
    if state["options"]["save"]:
        from .store import save_findings, set_status
        from .schemas import Finding
        save_findings(state["run_id"], state["set_id"], [Finding.model_validate(f) for f in fs])
        set_status(state["run_id"], "paused", r["score"], r["tier"])
    _log(state, "approval_requested", {"tier": r["tier"], "required_role": r["required_role"]})
    return {"approval_request": req, "status": "paused", "steps": ["request_approval"]}


def human_approval(state: AuditState) -> dict:
    req = dict(state["approval_request"])
    if state.get("approval_error"):
        req["previous_answer_refused"] = state["approval_error"]
    answer = interrupt(req)                       # <- the graph PAUSES here until resume_audit()
    answer = answer if isinstance(answer, dict) else {}
    decision = str(answer.get("decision", "")).lower()
    role, approver = str(answer.get("role", "")).lower(), str(answer.get("approver", "")).strip()
    need = state["risk"]["required_role"]
    if decision not in ("approved", "rejected"):
        err = f"decision must be 'approved' or 'rejected', got {answer.get('decision')!r}"
    elif not approver:
        err = "approver name is required"
    elif ROLE_RANK.get(role, -1) < ROLE_RANK[need]:
        err = f"role {role!r} cannot sign off a {state['risk']['tier']} case (needs {need})"
    else:
        err = ""
    if err:
        _log(state, "approval_refused", {"error": err, "answer": answer})
        return {"approval_error": err, "steps": ["human_approval:refused"]}
    action = "release_payment" if decision == "approved" else "hold_payment"
    approval = {"decision": decision, "approver": approver, "role": role, "reason": answer.get("reason"),
                "action": action}
    if state["options"]["save"]:
        from .store import record_approval
        inv = state["extraction"]["invoice"]
        approval["approval_id"] = record_approval(state["run_id"], state["set_id"], action, approver, role,
                                                  decision, answer.get("reason"), vendor_id=state["vendor_id"],
                                                  invoice_number=inv["invoice_number"]["value"],
                                                  amount=inv["total"]["value"])
    _log(state, "approval_recorded", approval)
    if state["options"]["save"]:
        from .observability import decision_feedback
        decision_feedback(state["run_id"], decision, role, approver, answer.get("reason"), state["risk"]["tier"])
    return {"approval": approval, "decision": decision, "approval_error": "", "steps": ["human_approval"]}


# ------------------------------------------------------------------ actions (MCP)
def _auto_approval(state: AuditState) -> dict:
    r = state["risk"]
    approval = {"decision": "approved", "approver": "ledgerguard-auto", "role": "system_auto",
                "reason": f"risk score {r['score']} (auto tier)", "action": "release_payment"}
    if state["options"]["save"]:
        from .store import record_approval
        inv = state["extraction"]["invoice"]
        approval["approval_id"] = record_approval(state["run_id"], state["set_id"], "release_payment",
                                                  approval["approver"], "system_auto", "approved", approval["reason"],
                                                  vendor_id=state["vendor_id"],
                                                  invoice_number=inv["invoice_number"]["value"],
                                                  amount=inv["total"]["value"])
    return approval


def act(state: AuditState) -> dict:
    """Execute the decision through the MCP action server. Approved/cleared -> release_payment;
    rejected -> hold_payment + notify_vendor. The server checks the approval record again by itself."""
    o = state["options"]
    approval = state.get("approval") or _auto_approval(state)
    upd: dict = {"approval": approval, "steps": ["act"]}
    if not (o["save"] and o.get("actions", True)):
        upd["actions"] = [{"action": approval["action"], "status": "skipped",
                           "reason": "actions run only for saved audits"}]
        return upd
    if not registry.is_available("action_server"):
        upd["actions"] = [{"action": approval["action"], "status": "skipped",
                           "reason": "action_server disabled or its circuit breaker is open"}]
        _log(state, "actions_skipped", {"reason": "action_server unavailable"})
        return upd
    ids = {"run_id": state["run_id"], "approval_id": approval["approval_id"]}
    calls = [[approval["action"], ids]]
    if approval["decision"] == "rejected":
        calls.append(["notify_vendor", {**ids, "note": approval.get("reason") or ""}])
    try:
        res = _call(state, "action_server", {"calls": calls})["results"]
    except Exception as e:  # noqa: BLE001  the decision stands; the failed action is visible and can be retried
        res = [{"action": c[0], "status": "error", "reason": f"{type(e).__name__}: {str(e)[:300]}"} for c in calls]
    _log(state, "actions_done", {"results": [{k: r.get(k) for k in ("action", "status", "reason")} for r in res]})
    upd["actions"] = res
    return upd


# ------------------------------------------------------------------ end states
def finalize(state: AuditState) -> dict:
    r, fs = state["risk"], _all_findings(state)
    approval = state.get("approval")
    decision = state.get("decision")
    if r["tier"] == "auto":
        decision = "cleared"
        approval = approval or _auto_approval(state)
    if state["options"]["save"]:
        from .schemas import Finding
        from .store import finish_run, save_findings
        if r["tier"] == "auto":
            save_findings(state["run_id"], state["set_id"], [Finding.model_validate(f) for f in fs])
        summary = {"steps": state.get("steps", []), "skipped": state.get("skipped", []), "risk": r,
                   "observer": state.get("observer"), "approval": approval, "actions": state.get("actions", [])}
        finish_run(state["run_id"], "done", summary, None, decision=decision, risk_score=r["score"], tier=r["tier"])
        if approval and approval.get("role") != "system_auto" and decision in ("approved", "rejected"):
            from .store import record_review_outcome
            inv = state["extraction"]["invoice"]
            record_review_outcome(state["run_id"], state["vendor_id"], inv["invoice_number"]["value"], decision,
                                  approval.get("approver", ""), approval.get("reason"), fs)
        from .observability import outcome_feedback
        outcome_feedback(state["run_id"], r, fs, decision)
    _log(state, "run_finished", {"decision": decision, "tier": r["tier"]})
    return {"status": "done", "decision": decision, "approval": approval, "steps": ["finalize"]}


def fail(state: AuditState) -> dict:
    if state["options"]["save"]:
        from .store import finish_run
        finish_run(state["run_id"], "failed", {"error": state["error"], "steps": state.get("steps", [])}, None)
    _log(state, "run_failed", {"error": state["error"]})
    return {"status": "failed", "steps": ["fail"]}


# ------------------------------------------------------------------ graph
def build_graph(checkpointer=None):
    g = StateGraph(AuditState)
    for name, fn in [("supervisor", supervisor), ("extract", extract), ("contract", contract),
                     ("reconcile", reconcile), ("fraud", fraud), ("observe", observe), ("assess_risk", assess_risk),
                     ("request_approval", request_approval), ("human_approval", human_approval),
                     ("act", act), ("finalize", finalize), ("fail", fail)]:
        g.add_node(name, fn)
    g.add_edge(START, "supervisor")
    g.add_conditional_edges("supervisor", route, ["supervisor", *SPECIALISTS, "request_approval",
                                                  "human_approval", "finalize", "fail"])
    for n in SPECIALISTS + ["request_approval", "human_approval"]:
        g.add_edge(n, "supervisor")
    g.add_edge("finalize", END)
    g.add_edge("fail", END)
    return g.compile(checkpointer=checkpointer)


_MEMORY_SAVER = None


@contextmanager
def checkpointer(kind: str = "postgres") -> Iterator[Any]:
    """postgres: durable pause/resume across processes (Supabase). memory: same process only (tests/demos)."""
    global _MEMORY_SAVER
    if kind == "memory":
        if _MEMORY_SAVER is None:
            from langgraph.checkpoint.memory import InMemorySaver
            _MEMORY_SAVER = InMemorySaver()
        yield _MEMORY_SAVER
        return
    import psycopg
    from langgraph.checkpoint.postgres import PostgresSaver
    from psycopg.rows import dict_row

    from .config import require, settings
    require("db_url")
    from .db import CONNECT_KW
    with psycopg.connect(settings.db_url, autocommit=True, prepare_threshold=None, row_factory=dict_row,
                         **CONNECT_KW) as conn:
        saver = PostgresSaver(conn)
        saver.setup()                       # creates LangGraph's checkpoint tables once
        yield saver


def _outcome(graph, config: dict, result: dict) -> dict:
    st = graph.get_state(config).values
    out = {"thread_id": config["configurable"]["thread_id"], "set_id": st.get("set_id"),
           "vendor_id": st.get("vendor_id"),
           "status": st.get("status", "running"), "steps": st.get("steps", []), "risk": st.get("risk"),
           "decision": st.get("decision"), "approval": st.get("approval"), "error": st.get("error"),
           "skipped": st.get("skipped", []), "observer": st.get("observer"), "actions": st.get("actions", []),
           "findings": [f for f in _all_findings(st)] if st else [],
           "trace_id": str(config["run_id"]) if config.get("run_id") else None,
           "plan": st.get("plan")}
    pending = result.get("__interrupt__") if isinstance(result, dict) else None
    if pending:
        out["status"] = "paused"
        out["approval_request"] = pending[0].value
    return out


def _config(thread_id: str, set_id: str | None = None, phase: str = "audit") -> dict:
    """LangGraph config. run_id = the LangSmith root trace id of THIS invocation (stored in runs.trace_id for
    the audit; resumes get their own trace, logged in audit_log)."""
    from .observability import trace_config
    t = trace_config(set_id, thread_id, phase)
    name = f"audit:{set_id}" if phase == "audit" else f"resume:{set_id or thread_id}"
    return {"configurable": {"thread_id": thread_id}, "run_name": name, "run_id": t["run_id"],
            "tags": t["tags"], "metadata": {**t["metadata"], "thread_id": thread_id}, "recursion_limit": 60}


def audit_set(set_id: str, *, saver, **options) -> dict:
    """Run the audit until it finishes or pauses for approval. thread_id == runs.run_id."""
    o = {**DEFAULT_OPTIONS, **options}
    if not registry.is_enabled("supervisor"):
        raise AgentDisabled("supervisor is disabled")
    if o["save"]:
        from .store import create_run
        cfg = "topk" if o["contract_method"] == "topk" else ("full" if o["observer"] else "no_observer")
        run_id = create_run(set_id, config=cfg)
    else:
        run_id = str(uuid.uuid4())
    graph = build_graph(saver)
    config = _config(run_id, set_id)
    if o["save"]:
        from .observability import save_trace_id
        save_trace_id(run_id, config["run_id"])
    from .observability import scope
    from .usage import measure, record_run
    with scope(), measure() as use:
        result = graph.invoke({"set_id": set_id, "run_id": run_id, "options": o, "steps": [], "skipped": [],
                               "status": "running"}, config)
    if o["save"]:
        record_run(run_id, use)
    return {**_outcome(graph, config, result), "usage": use.as_dict()}


def audit_set_stream(set_id: str, *, saver, on_step=None, **options) -> dict:
    """Same as audit_set, but streams the graph and calls on_step(node, update, seconds) after every node
    (used by the Streamlit UI to show live progress). Returns the same outcome dict as audit_set."""
    import time as _time
    o = {**DEFAULT_OPTIONS, **options}
    if not registry.is_enabled("supervisor"):
        raise AgentDisabled("supervisor is disabled")
    if o["save"]:
        from .store import create_run
        cfg = "topk" if o["contract_method"] == "topk" else ("full" if o["observer"] else "no_observer")
        run_id = create_run(set_id, config=cfg)
    else:
        run_id = str(uuid.uuid4())
    graph = build_graph(saver)
    config = _config(run_id, set_id)
    if o["save"]:
        from .observability import save_trace_id
        save_trace_id(run_id, config["run_id"])
    interrupts: list = []
    t = _time.perf_counter()
    from .observability import scope
    from .usage import measure, record_run
    with scope(), measure() as use:
        for chunk in graph.stream({"set_id": set_id, "run_id": run_id, "options": o, "steps": [], "skipped": [],
                                   "status": "running"}, config, stream_mode="updates"):
            for node, update in chunk.items():
                now = _time.perf_counter()
                if node == "__interrupt__":
                    interrupts.extend(update)
                elif on_step:
                    on_step(node, update or {}, now - t)
                t = now
    if o["save"]:
        record_run(run_id, use)
    return {**_outcome(graph, config, {"__interrupt__": interrupts} if interrupts else {}), "usage": use.as_dict()}


def pending_request(thread_id: str, *, saver) -> dict | None:
    """The approval request a paused audit is waiting on (plus all findings), or None if it is not paused."""
    graph = build_graph(saver)
    snap = graph.get_state(_config(thread_id))
    if not snap.next:
        return None
    v = snap.values
    req = dict(v.get("approval_request") or {})
    if v.get("approval_error"):
        req["previous_answer_refused"] = v["approval_error"]
    req["all_findings"] = _all_findings(v)
    req["risk"] = v.get("risk")
    req["steps"] = v.get("steps", [])
    return req


def resume_audit(thread_id: str, answer: dict, *, saver) -> dict:
    """Give the human decision to a paused audit: {"decision", "approver", "role", "reason"}."""
    graph = build_graph(saver)
    snap = graph.get_state(_config(thread_id))
    if not snap.next:
        raise ValueError(f"run {thread_id} is not waiting for approval (status {snap.values.get('status')!r})")
    config = _config(thread_id, snap.values.get("set_id"), phase="resume")
    if (snap.values.get("options") or {}).get("save"):
        from .audit import log_event
        log_event("supervisor", "resume_trace", {"trace_id": str(config["run_id"])}, run_id=thread_id,
                  set_id=snap.values.get("set_id"))
    from .observability import scope
    from .usage import measure, record_run
    with scope(), measure() as use:
        result = graph.invoke(Command(resume=answer), config)
    if (snap.values.get("options") or {}).get("save"):
        record_run(thread_id, use)
    return {**_outcome(graph, config, result), "usage": use.as_dict()}


def mermaid() -> str:
    return build_graph().get_graph().draw_mermaid()
