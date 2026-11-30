"""Housekeeping.

    python -m scripts.maintenance --stale 30     # runs still 'running' after 30 min -> 'failed' (logged)
"""
from __future__ import annotations

import argparse

from ledgerguard.store import mark_stale_runs


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stale", type=int, default=30, help="minutes")
    a = ap.parse_args()
    print(f"{mark_stale_runs(a.stale)} stale run(s) marked as failed.")


if __name__ == "__main__":
    main()
