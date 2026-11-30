import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import time  # noqa: E402

import streamlit as st  # noqa: E402

from ui.common import guard_db, page, render_findings, render_outcome, step_summary  # noqa: E402
from ui.feedback import AuditJob, busy, explain, show_error  # noqa: E402

page("Ingest documents", "📥")
from ledgerguard import app_service as svc  # noqa: E402
from ledgerguard.ingest import DOC_LABELS, ingest_set  # noqa: E402
from ledgerguard.parsing import load_set  # noqa: E402
from ledgerguard.security import scan_docs  # noqa: E402

st.title("Ingest documents")
st.caption("Text PDFs only (no scanned images). Files are stored under fixed names, checked, and scanned for "
           "prompt injection before any agent reads them.")

# ------------------------------------------------------------------ 1. choose documents
st.subheader("1. Documents")
tab_up, tab_existing = st.tabs(["Upload new documents", "Use an existing set"])
with tab_up:
    with st.form("upload", clear_on_submit=False):
        cols = st.columns(3)
        ups = {d: cols[i].file_uploader(f"{DOC_LABELS[d]} (PDF)", type=["pdf"], key=f"up_{d}")
               for i, d in enumerate(["purchase_order", "goods_receipt", "invoice"])}
        go = st.form_submit_button("Validate & ingest", type="primary")
    if go:
        missing = [DOC_LABELS[d] for d, f in ups.items() if not f]
        res = None
        if missing:
            st.error(f"Please add the missing document(s): {', '.join(missing)}.", icon=":material/upload_file:")
        else:
            try:
                with busy("Checking the PDFs (readable text, size, document type, duplicates, prompt-injection "
                          "scan) and storing them …"):
                    res = ingest_set({d: (f.name, f.getvalue()) for d, f in ups.items()},
                                     uploaded_by=st.session_state.get("user") or "ui")
            except Exception as e:  # noqa: BLE001
                show_error(e, "storing the uploaded documents")
        if res is not None:
            for fc in res.files:
                icon = "✅" if fc.ok else "❌"
                st.write(f"{icon} **{DOC_LABELS[fc.doc_type]}** `{fc.file_name}` · {fc.pages} page(s) · "
                         f"{fc.chars} characters")
                for e in fc.errors:
                    st.error(e)
                for w in fc.warnings:
                    st.warning(w)
            if res.ok:
                st.success(f"Ingested as **{res.set_id}**.")
                st.session_state["active_set"] = res.set_id
                st.session_state.pop("last_outcome", None)
            else:
                st.error(res.message)

with tab_existing:
    sets = guard_db(svc.list_sets)
    ids = [s["set_id"] for s in sets]
    if ids:
        labels = {s["set_id"]: f"{s['set_id']}  ·  {s['source']}  ·  {s['split']}" for s in sets}
        pick = st.selectbox("Document set", ids, format_func=lambda i: labels[i])
        if st.button("Use this set"):
            st.session_state["active_set"] = pick
            st.session_state.pop("last_outcome", None)

set_id = st.session_state.get("active_set")
if not set_id:
    st.stop()

# ------------------------------------------------------------------ 2. preview
st.subheader(f"2. Preview — {set_id}")
try:
    with busy(f"Reading {set_id} …"):
        docs = load_set(set_id)
        hits = scan_docs(docs)
        files = svc.set_files(set_id)
except Exception as e:  # noqa: BLE001
    show_error(e, f"opening the documents of {set_id}")
    st.stop()
if hits:
    st.error(f"⚠️ {len(hits)} line(s) look like instructions to an AI (prompt injection). The agents will not "
             "follow them, and the set will be escalated to a senior reviewer.")
    for h in hits[:5]:
        st.markdown(f"> `{h['doc']} p{h['page']}` — {h['quote'][:200]}")
pcols = st.columns(3)
for i, (d, doc) in enumerate(docs.items()):
    with pcols[i]:
        st.markdown(f"**{DOC_LABELS[d]}** · {len(doc.pages)} page(s)")
        st.download_button("Download PDF", files[d].read_bytes(), file_name=f"{set_id}_{d}.pdf",
                           mime="application/pdf", key=f"dl_{d}")
        with st.expander("Text the agents will read"):
            st.code(doc.numbered()[:6000], language=None)

# ------------------------------------------------------------------ 3. run the audit
st.subheader("3. Run the audit")
vendors = guard_db(svc.vendors)
with st.form("run"):
    c1, c2 = st.columns(2)
    vopts = ["auto"] + [v["vendor_id"] for v in vendors]
    vnames = {v["vendor_id"]: f"{v['vendor_id']} · {v['name']}" for v in vendors}
    vendor = c1.selectbox("Vendor", vopts, format_func=lambda v: "Auto-detect from the purchase order"
                          if v == "auto" else vnames[v])
    method = c2.radio("Contract retrieval", ["agent", "topk"], horizontal=True,
                      format_func=lambda m: "Agentic (tools)" if m == "agent" else "Fixed top-k baseline")
    plan = c1.radio("Audit path", ["auto", "light", "full"], horizontal=True,
                    format_func={"auto": "Supervisor decides", "light": "Always light",
                                 "full": "Always full"}.get,
                    help="Light: all deterministic checks + code verification. Full: also the LLM support judge and "
                         "LLM explanations. 'Supervisor decides' picks FULL for high-value invoices, unknown vendors, "
                         "unverified bank accounts or injected text.")
    t1, t2, t3, t4 = st.columns(4)
    observer = t1.toggle("Observer agent", value=True, help="Verify every finding before a human sees it")
    judge = t2.toggle("LLM support judge", value=False,
                      help="Observer asks a second model (uses Groq quota). Always on in the FULL audit path.")
    explain = t3.toggle("LLM explanations", value=False,
                        help="Plain-language explanation per finding. Always on in the FULL audit path.")
    refresh = t4.toggle("Ignore cache", value=False,
                        help="Re-run the Extractor and the Contract agent's tool loop even if their results are cached "
                             "(costs Groq quota). Use it to see every LLM and tool step in LangSmith.")
    run = st.form_submit_button("▶ Run audit", type="primary")

job: AuditJob | None = st.session_state.get("audit_job")
if run:
    if job is not None and job.running:
        st.warning(f"An audit of {job.set_id} is still running - its progress is shown below. Start the next one "
                   "when it has finished.", icon=":material/hourglass_top:")
    else:
        opts = dict(contract_method=method, observer=observer, judge=judge, explain=explain, refresh=refresh, plan=plan,
                    vendor_id=None if vendor == "auto" else vendor)
        job = AuditJob(set_id, opts).start()
        st.session_state["audit_job"] = job
        st.session_state.pop("last_outcome", None)
        st.session_state.pop("last_audit_job", None)

if job is not None:
    # the audit runs in a background thread; this loop only redraws its progress twice a second, so the page
    # never looks frozen and a click elsewhere does not stop the audit
    box = st.empty()
    while job.running:
        with box.container():
            job.render(step_summary)
        time.sleep(0.5)
    box.empty()
    st.session_state.pop("audit_job", None)
    if job.error is not None:
        show_error(job.error, f"auditing {job.set_id}")
        st.caption("Partial progress before the error:")
        job.render_done(step_summary)
    else:
        st.session_state["last_outcome"] = job.result
        st.session_state["last_audit_job"] = job
        st.rerun()

out = st.session_state.get("last_outcome")
if out and out.get("set_id") == set_id:
    st.subheader("4. Result")
    if out.get("status") == "failed":
        title, fix = explain(RuntimeError(out.get("error") or ""))
        st.error(f"**The audit stopped - {title}.**\n\n{fix}\n\nThe run is saved as *failed* in "
                 "Runs & audit log; the exact error is shown below.", icon=":material/error:")
    render_outcome(out)
    last_job = st.session_state.get("last_audit_job")
    if last_job is not None and last_job.set_id == set_id:
        last_job.render_done(step_summary)
    st.markdown("**Findings**")
    render_findings(out.get("findings", []))
    if out.get("status") == "paused":
        st.page_link("pages/2_Review_queue.py", label="Go to the review queue →", icon=":material/fact_check:")
