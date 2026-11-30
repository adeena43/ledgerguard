"""Step 4b: chunk every contract, embed with Jina, store in Supabase pgvector, then test retrieval.

    python -m scripts.index_contracts            # index + evaluate fixed top-k on clause questions
    python -m scripts.index_contracts --eval     # only re-run the retrieval check
"""
from __future__ import annotations

import argparse
import json
from collections import Counter

from ledgerguard.chunking import chunk_contract
from ledgerguard.config import settings
from ledgerguard.db import fetch_all, get_conn, to_vector
from ledgerguard.embeddings import embed
from ledgerguard.retrieval import embedding_text, vector_search


def index(missing_only: bool = False) -> bool:
    contracts = fetch_all("select * from contracts order by contract_id")
    done = {r["contract_id"] for r in fetch_all(
        "select contract_id from contract_chunks where embedding is not null group by 1")}
    backends: Counter = Counter()
    total = 0
    failed: dict[str, str] = {}
    with get_conn() as conn:
        for c in contracts:
            if missing_only and c["contract_id"] in done:
                print(f"  {c['contract_id']:<16} already indexed, skipped")
                continue
            try:  # one failing contract (API error, quota) must not stop the others
                chunks, backend = chunk_contract(settings.data_dir / c["file_path"])
                vectors = embed([embedding_text(c, ch.model_dump()) for ch in chunks])
            except Exception as e:  # noqa: BLE001
                failed[c["contract_id"]] = f"{type(e).__name__}: {str(e)[:200]}"
                print(f"  {c['contract_id']:<16} FAILED {failed[c['contract_id']]}")
                continue
            backends[backend] += 1
            conn.execute("delete from contract_chunks where contract_id = %s", (c["contract_id"],))
            for ch, vec in zip(chunks, vectors):
                conn.execute(
                    "insert into contract_chunks (contract_id, vendor_id, chunk_index, section_id, "
                    "section_title, page, text, embedding) values (%s,%s,%s,%s,%s,%s,%s,%s::vector)",
                    (c["contract_id"], c["vendor_id"], ch.chunk_index, ch.section_id, ch.section_title,
                     ch.page, ch.text, to_vector(vec)))
            total += len(chunks)
            secs = sorted({ch.section_id for ch in chunks}, key=int)
            print(f"  {c['contract_id']:<16} {len(chunks):>2} chunks | sections {','.join(secs)} | "
                  f"pages {max(ch.page for ch in chunks)} | {backend}")
    print(f"Indexed {total} chunks this run (backends: {dict(backends)})")
    return verify_index(failed)


def verify_index(failed: dict[str, str] | None = None) -> bool:
    """Every contract must have embedded chunks, or the Contract agent sees nothing for that vendor."""
    rows = fetch_all("select k.contract_id, k.vendor_id, count(c.embedding) as n from contracts k "
                     "left join contract_chunks c on c.contract_id = k.contract_id group by 1, 2 order by 1")
    empty = [r["contract_id"] for r in rows if not r["n"]]
    if empty:
        print(f"[FAIL] {len(empty)}/{len(rows)} contracts have NO chunks: {', '.join(empty)}")
        for cid, err in (failed or {}).items():
            print(f"   {cid}: {err}")
        print("   Re-run:  python -m scripts.index_contracts --missing")
        return False
    print(f"[PASS] all {len(rows)} contracts indexed "
          f"({sum(r['n'] for r in rows)} chunks across {len({r['vendor_id'] for r in rows})} vendors)")
    return True


def evaluate(k: int = 3) -> None:
    qs = json.loads((settings.data_dir / "clause_questions.json").read_text(encoding="utf-8"))
    hit1 = hitk = 0
    misses = []
    for q in qs:
        res = vector_search(q["question"], q["vendor_id"], k=k)
        keys = [(r["contract_id"], r["section_id"]) for r in res]
        gold = (q["gold_contract_id"], q["gold_section_id"])
        hit1 += keys[:1] == [gold]
        hitk += gold in keys
        if gold not in keys:
            misses.append((q["question"][:70], gold, keys[:1]))
    n = len(qs)
    print(f"[INFO] fixed top-{k} baseline on {n} clause questions: hit@1 = {hit1}/{n} ({hit1/n:.0%}), "
          f"hit@{k} = {hitk}/{n} ({hitk/n:.0%})")
    for m in misses[:5]:
        print(f"   miss: {m[0]!r} gold={m[1]} top1={m[2]}")
    r = vector_search("What are the payment terms?", "V002", k=1)[0]
    print(f"[PASS] sample search V002 'payment terms' -> {r['contract_id']} s{r['section_id']} "
          f"{r['section_title']} (p{r['page']}, score {r['score']:.2f})")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--eval", action="store_true")
    ap.add_argument("--missing", action="store_true", help="only index contracts that have no chunks yet")
    ap.add_argument("--check", action="store_true", help="only verify that every contract is indexed")
    a = ap.parse_args()
    if a.check:
        raise SystemExit(0 if verify_index() else 1)
    ok = True if a.eval else index(missing_only=a.missing)
    if ok:
        evaluate()
    else:
        raise SystemExit(1)
