"""Step 8: run the Fraud agent (time-aware vendor memory) and score it against the gold labels.

Offline (no Groq / database): oracle extraction + vendor memory from data/vendors.json
    python -m scripts.run_fraud --set ATK-0001 --source gold --memory json --no-llm
    python -m scripts.run_fraud --eval --split all --source gold --memory json

Live: real Extractor output (cached) + vendor memory from Supabase (run scripts.seed_db first)
    python -m scripts.run_fraud --set SET-0002                     # + LLM explanations
    python -m scripts.run_fraud --eval --split attack --n 5
    python -m scripts.run_fraud --memory-demo                      # shows the time-aware bank lookups
"""
from __future__ import annotations

import argparse
from datetime import date

from ledgerguard.agents.fraud import run_fraud
from ledgerguard.gold import FRAUD_TYPES
from ledgerguard.pipeline import get_extraction
from ledgerguard.vendor_memory import get_memory
from scripts.common import Scorer, save_result, sets_for, show_report


def extraction(set_id: str, source: str, refresh: bool):
    if source == "gold":
        from ledgerguard.gold import extraction_from_gold
        return extraction_from_gold(set_id)
    return get_extraction(set_id, refresh)


def memory_demo(kind: str) -> None:
    mem = get_memory(kind)
    print(f"Time-aware bank lookups ({kind} memory): which verified account did we know on each date?")
    for vid in ("V003", "V005", "V001"):
        for d in (date(2026, 3, 15), date(2026, 5, 30), date(2026, 6, 15)):
            accts = [b["account_number"] for b in mem.accounts_on(vid, d)]
            print(f"  {vid} on {d}: {accts or 'none'}")
    print("V003/V005 switch accounts on 2026-06-01 (change recorded 2026-05-27); V001 never changes.")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", default="SET-0002")
    ap.add_argument("--source", default="live", choices=["live", "gold"])
    ap.add_argument("--memory", default="db", choices=["db", "json"])
    ap.add_argument("--eval", action="store_true")
    ap.add_argument("--split", default="dev", choices=["dev", "test", "attack", "all"])
    ap.add_argument("--n", type=int, default=None)
    ap.add_argument("--no-llm", action="store_true")
    ap.add_argument("--llm", action="store_true", help="with --eval: also generate explanations")
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--memory-demo", action="store_true")
    a = ap.parse_args()

    if a.memory_demo:
        memory_demo(a.memory)
        return
    mem = get_memory(a.memory)
    if not a.eval:
        rep = run_fraud(extraction(a.set, a.source, a.refresh), mem, explain=not a.no_llm)
        show_report(rep, a.set, FRAUD_TYPES)
        return

    sc = Scorer(FRAUD_TYPES)
    for sid in sets_for(a.split, a.n):
        rep = run_fraud(extraction(sid, a.source, a.refresh), mem, explain=a.llm)
        ok = sc.add(sid, rep)
        print(f"  {'OK  ' if ok else 'DIFF'} {sid}: {[f.check_name for f in rep.findings if f.severity != 'info'] or 'clean'}")
    res = sc.report(f"Fraud agent [{a.source}, memory={a.memory}]")
    save_result(f"fraud_{a.source}_{a.split}.json", res)


if __name__ == "__main__":
    main()
