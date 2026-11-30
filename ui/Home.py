"""LedgerGuard UI - start with:   streamlit run ui/Home.py   (from the project root)"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import streamlit as st  # noqa: E402

from ui.common import TIER_TEXT, guard_db, page, table  # noqa: E402

page("Home")
from ledgerguard import app_service as svc  # noqa: E402

st.title("LedgerGuard")
st.write("Upload a **purchase order, goods receipt and invoice**, and the agents check them against the vendor's "
         "contract and history. Risky invoices **pause for a human decision**; clean ones are cleared automatically.")

c = guard_db(svc.counts)
m = st.columns(6)
m[0].metric("Document sets", c["sets"], f"{c['uploaded']} uploaded", delta_color="off")
m[1].metric("Audit runs", c["runs"])
m[2].metric("Waiting for a human", c["paused"])
m[3].metric("Cleared automatically", c["cleared"])
m[4].metric("Approved / rejected", f"{c['approved']} / {c['rejected']}")
m[5].metric("Failed runs", c["failed"])

st.subheader("Start here")
n = st.columns(3)
n[0].page_link("pages/1_Ingest_documents.py", label="Ingest documents & run an audit", icon=":material/upload_file:")
n[1].page_link("pages/2_Review_queue.py", label=f"Review queue ({c['paused']} waiting)", icon=":material/fact_check:")
n[2].page_link("pages/3_Runs_and_audit_log.py", label="Runs & audit log", icon=":material/history:")
n = st.columns(3)
n[0].page_link("pages/4_Vendors_and_contracts.py", label="Vendors & contracts", icon=":material/storefront:")
n[1].page_link("pages/5_Agents.py", label="Agents (management layer)", icon=":material/smart_toy:")

st.subheader("Latest audit runs")
rows = guard_db(lambda: svc.recent_runs(limit=15))
for r in rows:
    r["tier"] = (r.get("tier") or "-")
table(rows, ["started_at", "set_id", "status", "risk_score", "tier", "decision", "config", "run_id"])
st.caption("Tiers: " + " · ".join(TIER_TEXT.values())
           + " — 0-19 auto, 20-49 reviewer, 50+ senior; hard overrides (bank change, duplicate, injection...) "
             "always escalate.")
