import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import streamlit as st  # noqa: E402

from ui.common import TIER_BADGE, cell, guard_db, page, render_actions, render_findings, table  # noqa: E402
from ui.feedback import busy  # noqa: E402

page("Runs & audit log", "📜")
from ledgerguard import app_service as svc  # noqa: E402

st.title("Runs & audit log")
f1, f2, f3 = st.columns([1, 1, 2])
status = f1.selectbox("Status", ["all", "paused", "done", "failed", "running"])
limit = f2.number_input("Show last", 10, 500, 50, step=10)
text = f3.text_input("Set id contains", "")
rows = guard_db(lambda: svc.recent_runs(int(limit), None if status == "all" else status, text))
table(rows, ["started_at", "set_id", "status", "risk_score", "tier", "decision", "plan", "config", "latency_ms",
             "llm_calls", "cost_usd", "run_id"])
if not rows:
    st.stop()

ids = {str(r["run_id"]): f"{r['set_id']} · {r['status']} · {str(r['started_at'])[:16]}" for r in rows}
run_id = st.selectbox("Open a run", list(ids), format_func=lambda k: ids[k])
run = guard_db(lambda: svc.run_row(run_id))
c = st.columns(5)
c[0].metric("Set", run["set_id"])
c[1].metric("Status", run["status"].upper())
c[2].metric("Risk score", run["risk_score"] if run["risk_score"] is not None else "-")
c[3].markdown(f"**Tier**<br>{TIER_BADGE.get(run['tier'], '-')}", unsafe_allow_html=True)
c[4].metric("Decision", (run["decision"] or "-").upper())
if run.get("plan") or run.get("llm_calls"):
    reasons = run.get("plan_reasons") or []
    st.caption(f"**Audit path:** {(run.get('plan') or '-').upper()}"
               + (f" - {'; '.join(reasons)}" if reasons else "")
               + f"  ·  **Machine time:** {(run.get('latency_ms') or 0) / 1000:.1f} s  ·  "
               f"**LLM:** {run.get('llm_calls') or 0} call(s), {run.get('tokens_in') or 0:,} in / "
               f"{run.get('tokens_out') or 0:,} out tokens  ·  **Cost:** ≈ USD {float(run.get('cost_usd') or 0):.4f}")
if run["status"] == "paused":
    st.page_link("pages/2_Review_queue.py", label="Decide this case in the review queue →", icon=":material/fact_check:")
from ledgerguard import observability as obs
if not obs.enabled():
    st.caption(f"LangSmith tracing is {obs.status()}")
elif run.get("trace_id"):
    traces = [("Open this audit's trace in LangSmith ↗", str(run["trace_id"]))]
    traces += [(f"Decision trace ({str(r['ts'])[:16]}) ↗", r["trace_id"])
               for r in guard_db(lambda: svc.resume_traces(run_id)) if r.get("trace_id")]
    cols = st.columns(len(traces))
    with busy("Getting the LangSmith trace links …"):
        urls = {tid: obs.trace_url(tid) for _, tid in traces}
    for col, (label, tid) in zip(cols, traces):
        url = urls[tid]
        if url:
            col.link_button(label, url)
        else:
            col.caption(f"Trace `{tid[:8]}…` is still uploading - refresh the page in a few seconds.")
else:
    st.caption("This run has no LangSmith trace (it ran while tracing was off).")

t1, t2, t5, t3, t4 = st.tabs(["Findings", "Approvals", "Actions (MCP)", "Audit log timeline", "Raw result"])
with t1:
    render_findings(guard_db(lambda: svc.run_findings(run_id)), show_info=True)
with t2:
    table(guard_db(lambda: svc.run_approvals(run_id)))
with t5:
    acts = guard_db(lambda: svc.run_actions(run_id))
    st.caption("Executed and refused actions from the MCP action server (simulated: files in data/outbox/).")
    if not acts:
        st.caption("No actions yet (run still open, or decided before Part 2).")
    render_actions(acts)
    for a in acts:
        if a["action"] == "notify_vendor" and a["status"] == "executed" and a.get("approval_id"):
            draft = svc.email_draft(str(a["approval_id"]))
            if draft:
                with st.expander("E-mail draft to the vendor"):
                    st.code(draft, language=None)
with t3:
    ev = guard_db(lambda: svc.run_events(run_id))
    st.caption(f"{len(ev)} event(s), append-only. 'invoked' events come from the agent management layer.")
    table([{"ts": e["ts"], "actor": e["actor"], "event": e["event"], "payload": cell(e["payload"])} for e in ev])
with t4:
    st.json(run.get("result") or {}, expanded=False)
