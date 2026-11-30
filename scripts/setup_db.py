"""Step 2: create all LedgerGuard tables in Supabase, then verify them.

    python -m scripts.setup_db            # create (safe to re-run)
    python -m scripts.setup_db --reset    # DROP everything and recreate (deletes data!)
"""
from __future__ import annotations

import sys
from pathlib import Path

from ledgerguard.config import settings
from ledgerguard.db import get_conn, to_vector

SCHEMA = Path(__file__).resolve().parent.parent / "ledgerguard" / "schema.sql"

TABLES = [  # drop order (children first)
    "simulated_actions", "approvals", "findings", "runs", "invoices_seen", "document_sets",
    "contract_chunks", "contracts", "vendor_disputes", "vendor_bank_history", "vendors", "audit_log",
]


def reset(conn) -> None:
    for t in TABLES:
        conn.execute(f"drop table if exists {t} cascade")
    print(f"Dropped {len(TABLES)} tables.")


def create(conn) -> None:
    sql = SCHEMA.read_text(encoding="utf-8").replace("{EMBED_DIM}", str(settings.embed_dim))
    conn.execute(sql)  # no parameters -> psycopg runs the whole script
    print(f"Schema applied (embedding dim = {settings.embed_dim}).")


def verify(conn) -> None:
    rows = conn.execute(
        "select table_name from information_schema.tables where table_schema='public'"
    ).fetchall()
    present = {r["table_name"] for r in rows}
    missing = [t for t in TABLES if t not in present]
    assert not missing, f"missing tables: {missing}"
    print(f"[PASS] all {len(TABLES)} tables exist")

    ext = conn.execute("select extversion from pg_extension where extname='vector'").fetchone()
    assert ext, "pgvector not enabled"
    print(f"[PASS] pgvector enabled (v{ext['extversion']})")

    # round-trip test: vendor -> contract -> chunk with embedding -> similarity query -> clean up
    dim = settings.embed_dim
    conn.execute("insert into vendors (vendor_id, name) values ('V-TEST', 'Test Vendor') on conflict do nothing")
    conn.execute(
        "insert into contracts (contract_id, vendor_id, doc_type, effective_from, file_path) "
        "values ('C-TEST', 'V-TEST', 'contract', '2026-01-01', 'none') on conflict do nothing"
    )
    v1 = [1.0] + [0.0] * (dim - 1)
    v2 = [0.0, 1.0] + [0.0] * (dim - 2)
    for i, (txt, v) in enumerate([("price clause", v1), ("payment clause", v2)]):
        conn.execute(
            "insert into contract_chunks (contract_id, vendor_id, chunk_index, page, text, embedding) "
            "values ('C-TEST', 'V-TEST', %s, 1, %s, %s::vector) on conflict do nothing",
            (i, txt, to_vector(v)),
        )
    top = conn.execute(
        "select text, 1 - (embedding <=> %s::vector) as score from contract_chunks "
        "where vendor_id='V-TEST' order by embedding <=> %s::vector limit 1",
        (to_vector(v1), to_vector(v1)),
    ).fetchone()
    assert top["text"] == "price clause", top
    print(f"[PASS] vector search works (top hit: {top['text']!r}, score {top['score']:.2f})")

    conn.execute("insert into audit_log (actor, event) values ('setup', 'schema_verified')")
    print("[PASS] audit_log insert works")

    conn.execute("delete from vendors where vendor_id='V-TEST'")  # cascades to contract + chunks
    conn.execute("delete from audit_log where actor='setup'")
    print("[PASS] test rows cleaned up")


if __name__ == "__main__":
    with get_conn() as conn:
        if "--reset" in sys.argv:
            reset(conn)
        create(conn)
        verify(conn)
    print("\nStep 2 complete. Check Supabase -> Table Editor: you should see the 12 tables (empty).")
