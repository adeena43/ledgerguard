"""Step 6: run the Contract agent and compare it with the fixed top-k baseline.

    python -m scripts.run_contract_agent --vendor V002                 # agent, one vendor (has an amendment)
    python -m scripts.run_contract_agent --vendor V002 --method topk   # baseline, same vendor
    python -m scripts.run_contract_agent --compare                     # both methods, all 6 vendors
    python -m scripts.run_contract_agent --qa --n 12                   # clause questions: agent vs top-k hit rate
Add --refresh to ignore the cache.
"""
from __future__ import annotations

import argparse
import json

from ledgerguard.agents.contract_agent import (answer_clause_question, get_contract_terms, gold_terms,
                                               score_terms)
from ledgerguard.config import settings
from ledgerguard.retrieval import vector_search

VENDORS = ["V001", "V002", "V003", "V004", "V005", "V006"]


def show(vendor: str, method: str, refresh: bool) -> None:
    r = get_contract_terms(vendor, method, use_cache=not refresh)
    t = r.terms
    print(f"\n=== {vendor} [{method}] {'(cached)' if r.cached else f'{r.latency_ms} ms'}")
    print("Tool calls:")
    for c in r.tool_calls:
        print("  -", c)
    print(f"Contract {t.base_contract_id}: {t.term_start} -> {t.term_end}")
    for x in sorted(t.rates, key=lambda x: (x.sku, x.valid_from)):
        print(f"  rate {x.sku:<10} {x.unit_price:>8} from {x.valid_from}  [{x.contract_id} s{x.section_id} p{x.page}]")
    for p in t.payment_terms:
        print(f"  terms Net {p.days} from {p.valid_from}  [{p.contract_id} s{p.section_id}] {p.quote[:60]!r}")
    print(f"  discount {t.discount_pct.value}% at >= {t.discount_threshold_units.value} units "
          f"[{t.discount_pct.contract_id} s{t.discount_pct.section_id}]")
    print(f"  bank rule: {t.bank_change_rule.value[:90]}")
    c = r.citation_check
    print(f"Citations valid: {c['valid']}/{c['checked']}")
    for b in c["invalid"][:5]:
        print(f"  invalid: {b['field']} -> {b['error']}")
    print("Score vs gold:", score_terms(t, gold_terms(vendor)))


def compare(refresh: bool) -> None:
    rows = []
    for method in ("topk", "agent"):
        for v in VENDORS:
            r = get_contract_terms(v, method, use_cache=not refresh)
            s = score_terms(r.terms, gold_terms(v))
            c = r.citation_check
            rows.append({"vendor": v, "method": method, **s, "citations": f"{c['valid']}/{c['checked']}",
                         "latency_s": round(r.latency_ms / 1000, 1), "tool_calls": len(r.tool_calls)})
            print(f"  {method:<5} {v}: all_correct={s['all_correct']!s:<5} rates={s['rates']:<6} "
                  f"terms={s['terms']} discount={s['discount']!s:<5} citations={c['valid']}/{c['checked']} "
                  f"calls={len(r.tool_calls)} {r.latency_ms/1000:.1f}s")
    for method in ("topk", "agent"):
        ok = sum(r["all_correct"] for r in rows if r["method"] == method)
        print(f"[{method}] vendors with fully correct terms: {ok}/{len(VENDORS)}")
    out = settings.data_dir / "results"
    out.mkdir(exist_ok=True)
    (out / "contract_terms_compare.json").write_text(json.dumps(rows, indent=2), encoding="utf-8")


def qa(n: int) -> None:
    qs = json.loads((settings.data_dir / "clause_questions.json").read_text(encoding="utf-8"))
    # spread across vendors, and include every amendment question
    amend = [q for q in qs if q["gold_contract_id"].endswith("-A1")]
    rest = [q for q in qs if q not in amend]
    picked = (amend + rest)[:n]
    res = {"agent": [0, 0], "topk": [0, 0]}
    rows = []
    for q in picked:
        gold = (q["gold_contract_id"], q["gold_section_id"])
        tk = [(h["contract_id"], h["section_id"]) for h in vector_search(q["question"], q["vendor_id"], k=3)]
        ans, calls = answer_clause_question(q["vendor_id"], q["question"])
        ag = [(c.contract_id, str(c.section_id)) for c in ans.citations][:3]
        for name, keys in (("topk", tk), ("agent", ag)):
            res[name][0] += keys[:1] == [gold]
            res[name][1] += gold in keys
        rows.append({"q": q["question"], "gold": gold, "topk": tk, "agent": ag, "answer": ans.answer, "calls": calls})
        print(f"  {'OK ' if ag[:1] == [gold] else 'MISS'} agent | {'OK ' if tk[:1] == [gold] else 'MISS'} topk | "
              f"{q['vendor_id']} {q['question'][:60]}")
    m = len(picked)
    for name in ("topk", "agent"):
        print(f"[{name}] hit@1 = {res[name][0]}/{m} ({res[name][0]/m:.0%})   hit@3 = {res[name][1]}/{m} ({res[name][1]/m:.0%})")
    out = settings.data_dir / "results"
    out.mkdir(exist_ok=True)
    (out / "clause_qa_compare.json").write_text(json.dumps({"summary": res, "n": m, "rows": rows}, indent=2,
                                                           default=str), encoding="utf-8")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--vendor", default="V002")
    ap.add_argument("--method", default="agent", choices=["agent", "topk"])
    ap.add_argument("--compare", action="store_true")
    ap.add_argument("--qa", action="store_true")
    ap.add_argument("--n", type=int, default=12)
    ap.add_argument("--refresh", action="store_true")
    a = ap.parse_args()
    if a.compare:
        compare(a.refresh)
    elif a.qa:
        qa(a.n)
    else:
        show(a.vendor, a.method, a.refresh)
