"""Step 3b: load vendor memory, contracts and document sets into Supabase.

    python -m scripts.seed_db

Wipes the data tables first (vendors, bank history, disputes, contracts, chunks, document sets,
invoices_seen) so it always matches data/. Runs, findings, approvals and audit log are also cleared.
"""
from __future__ import annotations

import json

from ledgerguard.config import settings
from ledgerguard.db import get_conn

WIPE = ("simulated_actions, approvals, findings, runs, invoices_seen, document_sets, contract_chunks, "
        "contracts, vendor_disputes, vendor_bank_history, vendors, audit_log")


def main() -> None:
    root = settings.data_dir
    vendors = json.loads((root / "vendors.json").read_text(encoding="utf-8"))
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))

    with get_conn() as conn:
        conn.execute(f"truncate {WIPE} restart identity cascade")
        for v in vendors:
            conn.execute("insert into vendors (vendor_id, name, address, email) values (%s,%s,%s,%s)",
                         (v["vendor_id"], v["name"], v["address"], v["email"]))
            for b in v["bank_history"]:
                conn.execute(
                    "insert into vendor_bank_history (vendor_id, bank_name, account_number, valid_from, "
                    "valid_to, recorded_at, source, verified) values (%s,%s,%s,%s,%s,%s,%s,%s)",
                    (v["vendor_id"], b["bank_name"], b["account_number"], b["valid_from"], b["valid_to"],
                     b["recorded_at"], b["source"], b["verified"]))
            for d in v["disputes"]:
                conn.execute(
                    "insert into vendor_disputes (vendor_id, invoice_number, issue_type, outcome, decided_at) "
                    "values (%s,%s,%s,%s,%s)",
                    (v["vendor_id"], d["invoice_number"], d["issue_type"], d["outcome"], d["decided_at"]))
            for h in v["history_invoices"]:
                conn.execute(
                    "insert into invoices_seen (vendor_id, invoice_number, invoice_date, total, bank_account, "
                    "status) values (%s,%s,%s,%s,%s,%s)",
                    (v["vendor_id"], h["invoice_number"], h["invoice_date"], h["total"], h["bank_account"],
                     h["status"]))
            for c in v["contracts"]:  # base contract first, so the amendment's parent exists
                conn.execute(
                    "insert into contracts (contract_id, vendor_id, doc_type, parent_contract_id, title, "
                    "effective_from, effective_to, file_path) values (%s,%s,%s,%s,%s,%s,%s,%s)",
                    (c["contract_id"], c["vendor_id"], c["doc_type"], c["parent_contract_id"], c["title"],
                     c["effective_from"], c["effective_to"], c["file"]))
        for m in manifest:
            labels = (root / m["folder"] / "labels.json").read_text(encoding="utf-8")
            conn.execute(
                "insert into document_sets (set_id, vendor_id, split, folder, labels) values (%s,%s,%s,%s,%s::jsonb)",
                (m["set_id"], m["vendor_id"], m["split"], m["folder"], labels))

        counts = {t: conn.execute(f"select count(*) as n from {t}").fetchone()["n"] for t in
                  ["vendors", "vendor_bank_history", "vendor_disputes", "invoices_seen", "contracts",
                   "document_sets"]}
    for t, n in counts.items():
        print(f"[PASS] {t:<20} {n} rows")
    print("\nStep 3 complete. Contract chunks are added in Step 4.")


if __name__ == "__main__":
    main()
