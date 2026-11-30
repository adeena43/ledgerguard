"""Apply database migrations (ledgerguard/migrations/NNN_*.sql) in order. Safe to re-run.

    python -m scripts.migrate            # apply new migrations
    python -m scripts.migrate --status   # list applied / pending
"""
from __future__ import annotations

import argparse
from pathlib import Path

from ledgerguard.db import get_conn

MIGRATIONS = Path(__file__).resolve().parent.parent / "ledgerguard" / "migrations"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--status", action="store_true")
    a = ap.parse_args()
    files = sorted(MIGRATIONS.glob("*.sql"))
    with get_conn() as conn:
        conn.execute("create table if not exists schema_migrations (name text primary key, "
                     "applied_at timestamptz not null default now())")
        done = {r["name"] for r in conn.execute("select name from schema_migrations").fetchall()}
        for f in files:
            if f.name in done:
                print(f"  [applied] {f.name}")
                continue
            if a.status:
                print(f"  [pending] {f.name}")
                continue
            conn.execute(f.read_text(encoding="utf-8"))
            conn.execute("insert into schema_migrations (name) values (%s)", (f.name,))
            print(f"  [PASS] applied {f.name}")
    print("Database is up to date." if not a.status else "")


if __name__ == "__main__":
    main()
