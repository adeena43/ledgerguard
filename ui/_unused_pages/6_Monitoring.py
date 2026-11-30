import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import streamlit as st  # noqa: E402

from ui.common import guard_db, page, table  # noqa: E402

page("Monitoring", "📈")
from ledgerguard import app_service as svc  # noqa: E402
from ledgerguard import observability as obs  # noqa: E402
from ledgerguard.config import settings  # noqa: E402

st.title("📈 Monitoring")
days = st.radio("Window", [1, 7, 30], index=1, horizontal=True, format_func=lambda d: f"last {d} day(s)")
mon = guard_db(lambda: svc.monitoring(days))

# ------------------------------------------------------------------ operations (Supabase)
st.subheader("Operations (Supabase)")
per_day = mon["per_day"]
total = sum(int(r["runs"]) for r in per_day)
failed = sum(int(r["failed"]) for r in per_day)
auto = sum(int(r["auto_cleared"]) for r in per_day)
human = sum(int(r["to_humans"]) for r in per_day)
lat = mon["latency"] or {}
c = st.columns(5)
c[0].metric("Audit runs", total)
c[1].metric("Failed", failed, f"{100 * failed / total:.0f}%" if total else None, delta_color="inverse")
c[2].metric("Cleared automatically", auto)
c[3].metric("Sent to humans", human)
c[4].metric("Avg / p95 latency", f"{(lat.get('avg_ms') or 0) / 1000:.0f}s / {(lat.get('p95_ms') or 0) / 1000:.0f}s")
if per_day:
    import pandas as pd
    df = pd.DataFrame([{"day": str(r["day"]), "auto cleared": int(r["auto_cleared"]), "to humans": int(r["to_humans"]),
                        "failed": int(r["failed"])} for r in per_day]).set_index("day")
    st.bar_chart(df)
a, b, d = st.columns(3)
with a:
    st.markdown("**Risk tiers**")
    table(mon["tiers"])
with b:
    st.markdown("**Decisions**")
    table(mon["decisions"])
with d:
    st.markdown("**Human sign-offs**")
    table(mon["approvers"])
a, b = st.columns(2)
with a:
    st.markdown("**Findings by check** (non-info)")
    table(mon["findings"])
with b:
    st.markdown("**MCP actions**")
    table(mon["actions"])
    st.caption("refused = an action attempt without a valid approval (or a second payment) - each one is logged.")

with st.expander("Maintenance: runs stuck in 'running'"):
    mins = st.number_input("Mark runs as failed if still running after (minutes)", 5, 1440, 30)
    if st.button("Clean up stale runs"):
        n = guard_db(lambda: svc.mark_stale_runs(int(mins)))
        st.success(f"{n} run(s) marked failed (audit_log: run_marked_stale).")

# ------------------------------------------------------------------ LangSmith
st.subheader("Tracing (LangSmith)")
if not obs.enabled():
    st.warning(f"LangSmith tracing is {obs.status()}")
    st.stop()
st.caption(f"Project **{settings.langsmith_project}** on {obs.project_url()}. Trace names: `audit:<set>` / "
           "`resume:<set>` → graph nodes → `agent:<name>` → steps (parse_pdf, contract tools, "
           "contract_vector_search, reconcile_checks, fraud_checks, verify_finding, risk_scoring, mcp:<tool> → "
           "mcp_server:<tool>) and LLM calls. Feedback on each audit trace: "
           "human_decision, risk_tier, risk_score, auto_cleared, observer_rejected, prompt_injection_detected.")
with st.spinner("Reading LangSmith …"):
    traces = obs.recent_traces(25)
    usage = obs.llm_usage(300)
st.markdown("**Latest traces**")
table(traces, ["start", "name", "status", "latency_s", "tokens", "tags", "error", "trace_id"])
pick = st.selectbox("Open a trace", [t["trace_id"] for t in traces if t.get("trace_id")] or ["-"])
if pick != "-":
    url = obs.trace_url(pick)
    if url:
        st.link_button("Open in LangSmith ↗", url)
    else:
        st.caption("Trace not uploaded yet (LangSmith uploads in the background) - try again in a few seconds.")
st.markdown("**LLM usage per model** (last 300 LLM calls)")
if usage.get("error"):
    st.warning(usage["error"])
else:
    table([{"model": k, **v} for k, v in usage.items()])
