import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import streamlit as st  # noqa: E402

from ui.common import TIER_BADGE, guard_db, page, render_findings, render_outcome  # noqa: E402
from ui.feedback import busy, show_error  # noqa: E402

page("Review queue", "✅")
from ledgerguard import app_service as svc  # noqa: E402
from ledgerguard.parsing import load_set  # noqa: E402

st.title("Review queue")
st.caption("Audits paused by the Supervisor, waiting for a human. The role must match the tier "
           "(review → reviewer or senior, escalate → senior). Roles are self-declared in this prototype "
           "(no login), but every decision is recorded with the approver's name in `approvals` and `audit_log`.")

# result of the last decision (kept in session_state so it survives the page reload after submitting)
last = st.session_state.pop("last_decision", None)
if last:
    with st.container(border=True):
        st.success(f"Decision recorded for **{last['set_id']}** by {last['approver']}.")
        render_outcome(last["out"])

rows = guard_db(svc.paused_runs)
if not rows:
    st.success("Nothing is waiting for a decision. 🎉")
    st.stop()

labels = {str(r["run_id"]): f"{r['set_id']}  ·  score {r['risk_score']}  ·  {r['tier']}  ·  since "
                            f"{str(r['started_at'])[:16]}" for r in rows}
run_id = st.selectbox(f"{len(rows)} audit(s) waiting", list(labels), format_func=lambda k: labels[k])
req = guard_db(lambda: svc.approval_request(run_id), "loading the paused audit")
if not req:
    st.warning("This run is no longer paused (it was decided elsewhere). Refresh the page.")
    st.stop()

r = req.get("risk") or {}
c = st.columns(5)
c[0].metric("Set", req.get("set_id"))
c[1].metric("Invoice", req.get("invoice_number"))
c[2].metric("Amount (USD)", f"{req.get('invoice_total', 0):,.2f}")
c[3].metric("Risk score", req.get("score"))
c[4].markdown(f"**Tier**<br>{TIER_BADGE.get(req.get('tier'), '-')}<br>needs **{req.get('required_role')}**",
              unsafe_allow_html=True)
if req.get("overrides"):
    st.warning("Hard overrides: " + "; ".join(req["overrides"]))
if req.get("previous_answer_refused"):
    st.error(f"Previous answer was refused: {req['previous_answer_refused']}")

left, right = st.columns([3, 2])
with left:
    st.markdown("#### Findings")
    render_findings(req.get("all_findings", []))
    with st.expander("Risk score breakdown"):
        for reason, pts in r.get("components", []):
            st.write(f"+{pts} · {reason}")
with right:
    st.markdown("#### Documents")
    try:
        with busy("Opening the documents …"):
            files = svc.set_files(req["set_id"])
            docs = load_set(req["set_id"])
        for d, doc in docs.items():
            with st.expander(d.replace("_", " ").title()):
                st.download_button("Download PDF", files[d].read_bytes(), file_name=f"{req['set_id']}_{d}.pdf",
                                   mime="application/pdf", key=f"dl_{d}")
                st.code(doc.numbered()[:5000], language=None)
    except FileNotFoundError:
        st.caption("Document files not found on this machine.")

    st.markdown("#### Decision")
    with st.form("decide"):
        approver = st.text_input("Approver name", st.session_state.get("user", ""))
        roles = ["reviewer", "senior"]
        role = st.selectbox("Your role", roles, index=roles.index(req.get("required_role", "reviewer"))
                            if req.get("required_role") in roles else 0)
        decision = st.radio("Decision", ["rejected", "approved"], horizontal=True,
                            format_func=lambda d: "❌ Reject (hold payment)" if d == "rejected"
                            else "✅ Approve (release payment)")
        reason = st.text_area("Reason (required)", placeholder="e.g. bank change not confirmed by call-back")
        ok = st.form_submit_button("Submit decision", type="primary")
    if ok:
        if not approver.strip() or not reason.strip():
            st.error("Please fill in " + " and ".join(x for x, v in (("your name", approver), ("a reason", reason))
                                                     if not v.strip()) + " - both are recorded in the audit log.",
                     icon=":material/edit_note:")
        else:
            out, err = None, None
            with busy("Recording the decision and executing it through the MCP action server (payment, hold or "
                      "e-mail draft; usually 10-20 s) - please don't click again …"):
                try:
                    out = svc.decide(run_id, decision, approver.strip(), role, reason.strip())
                except svc.DecisionInProgress as e:
                    err = str(e)
                except ValueError as e:              # already decided (e.g. a second click after the first finished)
                    err = f"This run was already decided ({e})."
                except Exception as e:  # noqa: BLE001
                    show_error(e, "recording the decision")
                    st.stop()
            if err:
                st.warning(err)
            elif out["status"] == "paused":
                st.error("Refused: " + (out.get("approval_request") or {}).get("previous_answer_refused", "see log"))
            else:
                st.session_state["last_decision"] = {"set_id": req["set_id"], "approver": approver.strip(), "out": out}
                st.rerun()
