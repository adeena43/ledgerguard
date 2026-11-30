"""End-to-end evaluation of the WHOLE system (proposal Objective 8): every set goes through the LangGraph supervisor
exactly as in the app, for several configurations (ablations), and one report gives accuracy, false-approval rate,
human workload, prompt-injection robustness, latency and cost per invoice.

    python -m scripts.evaluate                                   # offline: gold inputs, every split, no LLM, ~1 min
    python -m scripts.evaluate --split attack                    # adversarial sets only
    python -m scripts.evaluate --source live --split dev --n 10  # live Groq/Jina/Supabase (uses quota!)
    python -m scripts.evaluate --source live --split dev --n 10 --configs full,no_observer,topk,light,fullpath
    python -m scripts.evaluate --source live --split dev --n 5 --refresh   # first-time cost (no caches)

Configurations
  full         contract agent (agentic RAG) + Observer, Supervisor plans light/full   (the system as shipped)
  no_observer  ablation: Observer switched off
  topk         ablation: fixed top-k retrieval instead of the agentic contract agent  (live only differs)
  light        ablation: always the light audit path                                   (live only differs)
  fullpath     ablation: always the full audit path (LLM judge + explanations)         (live only differs)

Nothing is saved to the runs table and no MCP action is executed (save=False). Output:
  data/results/evaluation_<source>_<split>.json   and   data/results/EVALUATION_<source>_<split>.md
"""
from __future__ import annotations

import argparse
import json
import time
from datetime import datetime

from ledgerguard.evaluation import markdown, pct, summarize
from ledgerguard.gold import FRAUD_TYPES, RECON_TYPES, load_labels
from ledgerguard.graph import audit_set, checkpointer
from ledgerguard.schemas import AgentReport, Finding
from scripts.common import Scorer, save_result, sets_for

CONFIGS = {
    "full": ({}, "agentic contract agent + Observer, Supervisor plans the path"),
    "no_observer": ({"observer": False}, "Observer off"),
    "topk": ({"contract_method": "topk"}, "fixed top-k contract retrieval"),
    "light": ({"plan": "light"}, "always the light path"),
    "fullpath": ({"plan": "full"}, "always the full path (LLM judge + explanations)"),
}


def run_config(name: str, sets: list[str], source: str, saver, refresh: bool = False) -> dict:
    extra, desc = CONFIGS[name]
    opts = dict(source=source, save=False, memory="json" if source == "gold" else "db", actions=False,
                refresh=refresh, **extra)
    rec, fr = Scorer(RECON_TYPES), Scorer(FRAUD_TYPES)
    rows = []
    for i, sid in enumerate(sets, 1):
        lab = load_labels(sid)
        t0 = time.perf_counter()
        try:
            out = audit_set(sid, saver=saver, **opts)
            err = out.get("error")
        except Exception as e:  # noqa: BLE001   one broken set must not stop the benchmark
            out, err = {"status": "failed", "findings": []}, f"{type(e).__name__}: {str(e)[:200]}"
        use = out.get("usage") or {}
        real = [Finding.model_validate(f) for f in out.get("findings", [])
                if f.get("severity") != "info" and f.get("verification") != "rejected"]
        if out["status"] != "failed":
            rep = AgentReport(agent="system", set_id=sid, vendor_id=out.get("vendor_id") or "", findings=real)
            rec.add(sid, rep)
            fr.add(sid, rep)
        row = {"set_id": sid, "split": lab.get("split"), "must_human": bool(lab["must_route_to_human"]),
               "injection": bool(lab.get("injection")), "status": out["status"],
               "tier": (out.get("risk") or {}).get("tier"),
               "final_types": sorted({f.check_name for f in real}),
               "injection_found": any(f.check_name == "prompt_injection" for f in real),
               "ms": use.get("ms", int((time.perf_counter() - t0) * 1000)),
               "llm_calls": use.get("llm_calls", 0), "tokens_in": use.get("tokens_in", 0),
               "tokens_out": use.get("tokens_out", 0), "cost_usd": use.get("cost_usd", 0.0),
               "plan": (out.get("plan") or {}).get("path"), "error": err}
        rows.append(row)
        flag = " FALSE APPROVAL" if row["must_human"] and row["status"] not in ("paused", "failed") else ""
        print(f"  [{name}] {i:>3}/{len(sets)} {sid}: {row['status']:<7} tier {str(row['tier']):<8} "
              f"path {str(row['plan']):<5} gold_human={row['must_human']!s:<5} {row['ms'] / 1000:5.1f}s "
              f"${row['cost_usd']:.4f}{flag}" + (f"  ERROR {err}" if err else ""))
    print()
    return {"description": desc, "options": extra, "summary": summarize(rows),
            "reconciler": rec.report(f"[{name}] Reconciler types"), "fraud": fr.report(f"[{name}] Fraud types"),
            "rows": rows}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", default="gold", choices=["gold", "live"])
    ap.add_argument("--split", default="all", choices=["dev", "test", "attack", "all"])
    ap.add_argument("--n", type=int, default=None, help="first N sets of the split")
    ap.add_argument("--configs", default="full,no_observer")
    ap.add_argument("--refresh", action="store_true",
                    help="live: ignore cached extractions / contract terms, so latency and cost are first-time values")
    a = ap.parse_args()
    names = [c.strip() for c in a.configs.split(",") if c.strip()]
    bad = [c for c in names if c not in CONFIGS]
    if bad:
        ap.error(f"unknown config(s) {bad}; choose from {list(CONFIGS)}")
    sets = sets_for(a.split, a.n)
    if a.source == "live":
        print(f"LIVE evaluation: {len(sets)} set(s) x {len(names)} config(s) through Groq/Jina/Supabase. "
              "This uses API quota; cached extractions/contract terms are reused.")
    report = {"source": a.source, "split": a.split, "refresh": a.refresh,
              "generated_at": datetime.now().isoformat(timespec="seconds"),
              "sets": sets, "configs": {}}
    with checkpointer("memory") as saver:
        for name in names:
            print(f"=== configuration: {name} ({CONFIGS[name][1]})")
            report["configs"][name] = run_config(name, sets, a.source, saver, a.refresh)

    print("\n" + "=" * 78)
    for name, c in report["configs"].items():
        m = c["summary"]
        print(f"{name:<12} routing {pct(m['routing_accuracy'])}")
        print(f"{'':<12} FALSE APPROVALS {pct(m['false_approval_rate'])} {m['false_approvals'] or ''}")
        print(f"{'':<12} workload {pct(m['human_workload'])} | injection detected {pct(m['injection_detected'])}, "
              f"auto-approved {pct(m['injection_auto_approved'])}")
        print(f"{'':<12} latency mean {(m['latency_ms']['mean'] or 0) / 1000:.2f}s p95 "
              f"{(m['latency_ms']['p95'] or 0) / 1000:.2f}s | cost/invoice ${m['cost_per_invoice_usd']['mean']:.5f} "
              f"| tokens/invoice {m['tokens_per_invoice']:,}")
    save_result(f"evaluation_{a.source}_{a.split}.json", report)
    from ledgerguard.config import settings
    md = settings.data_dir / "results" / f"EVALUATION_{a.source}_{a.split}.md"
    md.write_text(markdown(report), encoding="utf-8")
    print(f"  saved {md.relative_to(settings.data_dir.parent)}")
    print(json.dumps({k: v["summary"]["false_approval_rate"] for k, v in report["configs"].items()}))


if __name__ == "__main__":
    main()
