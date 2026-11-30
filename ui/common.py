"""Shared helpers for the LedgerGuard Streamlit pages."""
from __future__ import annotations

import json
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import hmac
import os
import sys
import time

import streamlit as st


def _secrets_to_env() -> None:
    """Hosting (Streamlit Community Cloud / Hugging Face): keys arrive as st.secrets or environment variables.
    ledgerguard.config reads os.environ, so copy top-level secrets there BEFORE ledgerguard is imported.
    Locally there is no secrets file and .env is used as before."""
    try:
        items = dict(st.secrets)
    except Exception:  # noqa: BLE001   no secrets.toml: local run
        return
    for k, v in items.items():
        if isinstance(v, (str, int, float, bool)) and not os.environ.get(k):
            os.environ[k] = str(v)


_secrets_to_env()

from ui.theme import BRAND, tier_badge  # noqa: E402
from ui.theme import apply as apply_theme  # noqa: E402

TIER_BADGE = {t: tier_badge(t) for t in ("auto", "review", "escalate")}   # HTML: render with unsafe_allow_html=True
TIER_TEXT = {"auto": "● Auto", "review": "◆ Review", "escalate": "▲ Escalate"}
SEV_BADGE = {"high": ":red[HIGH]", "medium": ":orange[MEDIUM]", "low": ":blue[LOW]", "info": ":gray[INFO]"}
VER_BADGE = {"verified": ":green[verified]", "unverified": ":orange[unverified]", "rejected": ":red[rejected]",
             "pending": ":gray[not checked]"}
NODE_LABEL = {"extract": "Extractor agent", "contract": "Contract agent", "reconcile": "Reconciler agent",
              "fraud": "Fraud agent", "observe": "Observer agent", "assess_risk": "Risk engine",
              "request_approval": "Approval request", "human_approval": "Human approval",
              "act": "MCP actions", "finalize": "Finalize", "fail": "Failed"}
ACTION_ICON = {"executed": "✅", "refused": "⛔", "error": "⚠️", "skipped": "⏭️"}


def render_actions(actions: list[dict]) -> None:
    """Results of the MCP action server (release_payment / hold_payment / notify_vendor)."""
    for a in actions or []:
        d = a.get("detail") or {}
        if isinstance(d, str):
            try:
                d = json.loads(d)
            except ValueError:
                d = {}
        extra = ""
        if a.get("status") != "executed":
            why = a.get("reason") or d.get("reason") or ""
            st.markdown(f"{ACTION_ICON.get(a.get('status'), '•')} `{a.get('action')}` **{a.get('status')}**"
                        + (f" — {why}" if why else ""))
            continue
        if a.get("action") == "release_payment" and d:
            extra = f" · USD {d.get('amount', 0):,.2f} → {d.get('pay_to_bank')} {d.get('pay_to_account')} ({d.get('payment_ref')})"
        elif a.get("action") == "notify_vendor" and d:
            extra = f" · draft to {d.get('to')}: “{d.get('subject')}”"
        elif a.get("action") == "hold_payment" and d:
            extra = f" · invoice {d.get('invoice_number')} on hold"
        why = f" — {a.get('reason')}" if a.get("reason") else ""
        st.markdown(f"{ACTION_ICON.get(a.get('status'), '•')} `{a.get('action')}` **{a.get('status')}**{extra}{why}")


def page(title: str, icon: str = "🛡️") -> None:
    st.set_page_config(page_title=f"LedgerGuard - {title}", page_icon=icon, layout="wide")
    apply_theme()
    _secrets_to_env()                     # every run: hosted secrets can arrive after the first import
    if "ledgerguard.config" in sys.modules:
        sys.modules["ledgerguard.config"].refresh_from_env()
    _password_gate()
    if "ledgerguard.app_service" not in sys.modules:      # first page of a fresh app: imports take a few seconds
        from ui.feedback import busy
        with busy("Starting LedgerGuard (loading the agents) …"):
            import ledgerguard.app_service  # noqa: F401
            import ledgerguard.registry  # noqa: F401
    with st.sidebar:
        st.markdown(BRAND, unsafe_allow_html=True)
        st.session_state.setdefault("user", "")
        st.session_state["user"] = st.text_input("Your name (for the audit log)", st.session_state["user"])


def _password_gate() -> None:
    """When APP_PASSWORD is set (deployments), nothing is shown until the shared password is entered. Unset (local
    use): no gate. The name entered is the one recorded in the audit log for decisions and settings changes."""
    pw = os.environ.get("APP_PASSWORD", "")
    if not pw:
        return
    if st.session_state.get("authed"):
        with st.sidebar:
            if st.button("Sign out", key="signout"):
                st.session_state.clear()
                st.rerun()
        return
    _, mid, _ = st.columns([1, 2, 1])
    with mid:
        st.markdown(BRAND.replace('class="lg-name"', 'class="lg-name-dark"').replace('class="lg-sub"', 'class="lg-sub-dark"'),
                    unsafe_allow_html=True)
        st.subheader("Sign in")
        st.caption("This LedgerGuard deployment is private. Ask the team for the access password.")
        with st.form("login"):
            name = st.text_input("Your name (recorded in the audit log)")
            entered = st.text_input("Password", type="password")
            ok = st.form_submit_button("Sign in", type="primary")
        if ok:
            fails = st.session_state.get("login_fails", 0)
            if fails >= 3:
                time.sleep(min(2 * fails, 10))        # slow down guessing
            if not name.strip():
                st.error("Please enter your name - it is recorded with every decision.", icon=":material/badge:")
            elif hmac.compare_digest(entered.encode(), pw.encode()):
                st.session_state.update(authed=True, user=name.strip(), login_fails=0)
                st.rerun()
            else:
                st.session_state["login_fails"] = fails + 1
                st.error("Wrong password.", icon=":material/lock:")
    st.stop()


def guard_db(fn, doing: str = "loading data from the database"):
    """Run a DB call with a spinner (a slow connection can take 15 s); explained error + stop on failure."""
    from ui.feedback import guarded
    return guarded(fn, doing, label="Loading …")


def cell(v: Any) -> Any:
    if isinstance(v, uuid.UUID):
        return str(v)
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (dict, list)):
        return json.dumps(v, default=str)[:300]
    if isinstance(v, (datetime, date)):
        return v.isoformat(sep=" ", timespec="seconds") if isinstance(v, datetime) else v.isoformat()
    return v


def table(rows: list[dict], cols: list[str] | None = None, **kw) -> None:
    if not rows:
        st.caption("Nothing to show.")
        return
    cols = cols or list(rows[0].keys())
    data = [{c: cell(r.get(c)) for c in cols} for r in rows]
    try:                                    # newer Streamlit: width="stretch"
        st.dataframe(data, width="stretch", hide_index=True, **kw)
    except Exception:  # noqa: BLE001       # older Streamlit: use_container_width
        st.dataframe(data, use_container_width=True, hide_index=True, **kw)


def _evidence(f: dict) -> list[dict]:
    ev = f.get("evidence") or []
    if isinstance(ev, str):
        try:
            ev = json.loads(ev)
        except ValueError:
            ev = []
    return ev


def render_findings(findings: list[dict], show_info: bool = False) -> None:
    order = {"high": 0, "medium": 1, "low": 2, "info": 3}
    fs = sorted(findings, key=lambda f: order.get(f.get("severity"), 9))
    if not show_info:
        info = [f for f in fs if f.get("severity") == "info"]
        fs = [f for f in fs if f.get("severity") != "info"]
    if not fs:
        st.success("No problems found.")
    for f in fs:
        sku = f" · `{f['sku']}`" if f.get("sku") else ""
        impact = f" · overbilled **USD {f['amount_impact']:,.2f}**" if f.get("amount_impact") else ""
        ver = VER_BADGE.get(f.get("verification", "pending"), f.get("verification"))
        with st.container(border=True):
            st.markdown(f"{SEV_BADGE.get(f.get('severity'), f.get('severity'))} **{f.get('check_name')}**{sku}{impact}"
                        f" · Observer: {ver}")
            st.write(f.get("message", ""))
            if f.get("explanation") and f["explanation"] != f.get("message"):
                st.caption(f"Explanation: {f['explanation']}")
            if f.get("expected") or f.get("actual"):
                st.caption(f"Expected: {f.get('expected')} · Actual: {f.get('actual')}")
            if f.get("verification") in ("unverified", "rejected") and f.get("verification_note"):
                st.warning(f"Observer: {f['verification_note'][:400]}")
            for e in _evidence(f)[:4]:
                st.markdown(f"> `{e.get('doc')} p{e.get('page')}` — {e.get('quote', '')[:220]}")
    if not show_info and info:
        with st.expander(f"{len(info)} informational note(s)"):
            for f in info:
                st.caption(f"{f.get('check_name')}: {f.get('message')}")


def render_outcome(out: dict) -> None:
    status = out.get("status")
    r = out.get("risk") or {}
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Status", (status or "-").upper())
    c2.metric("Risk score", r.get("score", "-"))
    c3.markdown(f"**Tier**<br>{TIER_BADGE.get(r.get('tier'), '-')}", unsafe_allow_html=True)
    c4.metric("Decision", (out.get("decision") or "waiting").upper())
    if out.get("error"):
        st.error(out["error"])
    plan, use = out.get("plan") or {}, out.get("usage") or {}
    if plan or use:
        bits = []
        if plan:
            bits.append(f"**Audit path:** {plan.get('path', '-').upper()} - {'; '.join(plan.get('reasons', []))}")
        if use:
            bits.append(f"**This phase:** {use.get('ms', 0) / 1000:.1f} s · {use.get('llm_calls', 0)} LLM call(s) · "
                        f"{use.get('tokens_in', 0):,} in / {use.get('tokens_out', 0):,} out tokens · "
                        f"≈ USD {use.get('cost_usd', 0):.4f}")
        st.caption("  \n".join(bits))
    if r.get("overrides"):
        st.warning("Hard overrides: " + "; ".join(r["overrides"]))
    if out.get("skipped"):
        st.info(f"Skipped agents: {', '.join(out['skipped'])}")
    if status == "paused":
        req = out.get("approval_request") or {}
        st.info(f"⏸️ Waiting for a **{req.get('required_role', 'reviewer')}** decision — open **Review queue** "
                f"(run `{out.get('thread_id')}`).")
    elif status == "done":
        a = out.get("approval") or {}
        st.success(f"Decision **{(out.get('decision') or '').upper()}** — action `{a.get('action')}` signed off by "
                   f"{a.get('approver')} ({a.get('role')}).")
    if out.get("actions"):
        st.markdown("**Actions (MCP server)**")
        render_actions(out["actions"])
    with st.expander("Risk score breakdown"):
        for reason, pts in r.get("components", []):
            st.write(f"+{pts} · {reason}")


def step_summary(node: str, upd: dict) -> str:
    """One line describing what a graph node just did (for live progress)."""
    if upd.get("error"):
        return f"error: {upd['error'][:160]}"
    if node == "extract":
        x = upd.get("extraction", {})
        cc = x.get("citation_check", {})
        return (f"vendor {upd.get('vendor_id')} · invoice {x.get('invoice', {}).get('invoice_number', {}).get('value')}"
                f" · citations {cc.get('valid')}/{cc.get('checked')} · injection hits {len(x.get('injection_hits', []))}")
    if node == "contract":
        if upd.get("contract_missing"):
            return f"⚠️ {upd['contract_missing']} - continuing without contract terms (will escalate)"
        t = upd.get("terms", {})
        return f"{len(t.get('rates', []))} dated rates · {len(t.get('payment_terms', []))} payment-term version(s)"
    if node in ("reconcile", "fraud"):
        rep = upd.get("reconciler" if node == "reconcile" else "fraud", {})
        fs = rep.get("findings", [])
        names = sorted({f["check_name"] for f in fs if f.get("severity") != "info"})
        return f"{len(fs)} finding(s)" + (f": {', '.join(names)}" if names else "")
    if node == "observe":
        o = upd.get("observer", {})
        return f"verified {o.get('verified')} · unverified {o.get('unverified')} · rejected {o.get('rejected')}"
    if node == "assess_risk":
        r = upd.get("risk", {})
        return f"score {r.get('score')} → tier {str(r.get('tier')).upper()}"
    if node == "request_approval":
        return "paused for a human decision"
    if node == "act":
        return " · ".join(f"{a.get('action')} {a.get('status')}" for a in upd.get("actions", []))
    if node == "finalize":
        return f"decision {upd.get('decision')}"
    return ""
