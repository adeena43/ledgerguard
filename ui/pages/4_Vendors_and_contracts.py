import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import streamlit as st  # noqa: E402

from ui.common import guard_db, page, table  # noqa: E402
from ui.feedback import busy, show_error  # noqa: E402

page("Vendors & contracts", "🏢")
from ledgerguard import app_service as svc  # noqa: E402
from ledgerguard import ingest  # noqa: E402

st.title("Vendors & contracts")
st.caption("The Contract agent reads contracts from here, and the Fraud agent compares invoice bank details "
           "with the verified account on record for the invoice date.")
tab_v, tab_c = st.tabs(["Vendors & bank accounts", "Contracts & amendments"])
user = st.session_state.get("user") or "ui"

# ------------------------------------------------------------------ vendors
with tab_v:
    vs = guard_db(svc.vendors)
    table(vs)
    if vs:
        pick = st.selectbox("Vendor memory of", [v["vendor_id"] for v in vs])
        st.markdown("**Bank-account history** (time-aware: valid from / to, and when we learned it)")
        table(guard_db(lambda: svc.bank_history(pick)))
        st.markdown("**Dispute history** (updated by reviewers: a rejected invoice records its findings as "
                    "*upheld*; the Fraud agent cites upheld disputes on this vendor's next invoices)")
        table(guard_db(lambda: svc.disputes(pick)),
              ["recorded_at", "invoice_number", "issue_type", "outcome", "decided_by", "decided_at", "notes", "run_id"])

    a, b = st.columns(2)
    with a.form("new_vendor"):
        st.markdown("**Register a new vendor**")
        vid = st.text_input("Vendor id", guard_db(ingest.next_vendor_id))
        name = st.text_input("Legal name")
        addr = st.text_input("Address")
        email = st.text_input("Billing email")
        bank = st.text_input("Bank name (optional)")
        acct = st.text_input("Verified account number / IBAN (optional - without it, payments are refused)")
        vfrom = st.date_input("Account valid from", date.today())
        if st.form_submit_button("Register vendor", type="primary"):
            try:
                with busy(f"Registering {vid} …"):
                    ingest.register_vendor(vid, name, addr, email, bank, acct, vfrom, registered_by=user)
                st.success(f"Registered {vid}. Now upload its contract in the next tab.")
            except Exception as e:  # noqa: BLE001  (validation or DB error)
                show_error(e, f"registering vendor {vid}")
    with b.form("bank_change"):
        st.markdown("**Add or change a VERIFIED bank account**")
        st.caption("Only after confirming by call-back to a known contact (contract rule). Unverified changes "
                   "must never be entered here.")
        vid2 = st.selectbox("Vendor", [v["vendor_id"] for v in vs] or ["-"])
        bank2 = st.text_input("New bank name")
        acct2 = st.text_input("New account number")
        vfrom2 = st.date_input("New account valid from", date.today())
        who = st.text_input("Verified by (call-back done by)", user)
        if st.form_submit_button("Record bank change"):
            if not (bank2.strip() and acct2.strip() and who.strip()):
                st.error("Please fill in the bank name, the account number and who did the call-back.",
                     icon=":material/edit_note:")
            else:
                try:
                    with busy("Recording the verified bank account …"):
                        ingest.record_bank_change(vid2, bank2, acct2, vfrom2, verified_by=who)
                    st.success("Recorded. Earlier account closed the day before.")
                except Exception as e:  # noqa: BLE001
                    show_error(e, f"recording the bank change for {vid2}")

# ------------------------------------------------------------------ contracts
with tab_c:
    table(guard_db(svc.contracts))
    vs = guard_db(svc.vendors)
    if not vs:
        st.info("Register a vendor first.")
        st.stop()
    st.markdown("**Upload a contract or amendment** (text PDF with numbered sections, e.g. `3. PRICING`)")
    c1, c2 = st.columns(2)   # outside the form so the base-contract list follows the chosen vendor
    vid = c1.selectbox("Vendor", [v["vendor_id"] for v in vs], key="c_vendor",
                       format_func=lambda v: next(f"{x['vendor_id']} · {x['name']}" for x in vs if x["vendor_id"] == v))
    kind = c2.radio("Type", ["contract", "amendment"], horizontal=True, key="c_kind")
    bases = [k["contract_id"] for k in guard_db(lambda: svc.contracts(vid)) if k["doc_type"] == "contract"]
    parent = "-"
    if kind == "amendment":
        if not bases:
            st.warning(f"{vid} has no base contract yet - upload the contract first.")
            st.stop()
        parent = st.selectbox("Base contract", bases, key="c_parent")
    with st.form("contract"):
        d1, d2, d3 = st.columns(3)
        eff_from = d1.date_input("Effective from", date(date.today().year, 1, 1))
        eff_to = d2.date_input("Effective to", date(date.today().year, 12, 31))
        open_ended = d3.checkbox("No end date")
        title = st.text_input("Title (optional)")
        cid = st.text_input("Contract id (leave empty to generate, e.g. C-V007-2026 or C-V007-2026-A1)")
        up = st.file_uploader("Contract PDF", type=["pdf"])
        go = st.form_submit_button("Store & index", type="primary")
    if go:
        if not up:
            st.error("Please choose the contract PDF first.", icon=":material/upload_file:")
        else:
            with busy("Indexing the contract: splitting it into sections, embedding them with Jina and storing them "
                      "in Supabase (usually 10-40 s) …"):
                try:
                    s = ingest.ingest_contract(
                        vid, kind, up.name, up.getvalue(), eff_from, None if open_ended else eff_to, title,
                        parent_contract_id=None if parent == "-" else parent, contract_id=cid.strip() or None,
                        uploaded_by=user)
                    st.success(f"{s['contract_id']}: {s['chunks']} chunks, sections {', '.join(s['sections'])} "
                               f"({s['backend']}). Contract-terms cache cleared for {vid} "
                               f"({s['terms_cache_cleared']} file(s)), so the next audit re-reads it.")
                    for w in s["warnings"]:
                        st.warning(w)
                except Exception as e:  # noqa: BLE001
                    show_error(e, "indexing the contract")
