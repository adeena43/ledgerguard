"""Integration test: all four agents together on one set, results saved to Supabase.

    Extractor -> Contract agent -> Reconciler -> Fraud agent -> Observer -> runs / findings / audit_log

    python -m scripts.run_pipeline --set SET-0002                         # live, saves a run in Supabase
    python -m scripts.run_pipeline --set ATK-0001 --no-llm
    python -m scripts.run_pipeline --eval --split dev --n 5 --no-llm       # routing vs must_route_to_human
    python -m scripts.run_pipeline --set SET-0002 --source gold --no-save --no-llm   # fully offline
    python -m scripts.run_pipeline --eval --split dev --no-llm --judge         # Observer judge, no explanations
    python -m scripts.run_pipeline --eval --split dev --no-llm --no-observer   # ablation (runs.config=no_observer)
"""
from __future__ import annotations

import argparse

from ledgerguard.gold import FRAUD_TYPES, RECON_TYPES, load_labels
from ledgerguard.pipeline import run_pipeline
from ledgerguard.vendor_memory import get_memory
from scripts.common import Scorer, save_result, sets_for, show_report


def check_db(run_id: str) -> None:
    from ledgerguard.db import fetch_all, fetch_one
    run = fetch_one("select status, latency_ms, finished_at from runs where run_id=%s", (run_id,))
    n_f = fetch_one("select count(*) as n from findings where run_id=%s", (run_id,))["n"]
    events = fetch_all("select actor, event from audit_log where run_id=%s order by id", (run_id,))
    print(f"\nDatabase: run {run_id} status={run['status']} | {n_f} findings rows | audit trail:")
    for e in events:
        print(f"   {e['actor']:<15} {e['event']}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", default="SET-0002")
    ap.add_argument("--source", default="live", choices=["live", "gold"])
    ap.add_argument("--method", default="agent", choices=["agent", "topk"])
    ap.add_argument("--memory", default=None, choices=["db", "json"])
    ap.add_argument("--eval", action="store_true")
    ap.add_argument("--split", default="dev", choices=["dev", "test", "attack", "all"])
    ap.add_argument("--n", type=int, default=None)
    ap.add_argument("--no-llm", action="store_true")
    ap.add_argument("--no-save", action="store_true")
    ap.add_argument("--register", action="store_true", help="add the invoice to invoices_seen (duplicate memory)")
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--no-observer", action="store_true", help="ablation: skip the Observer")
    ap.add_argument("--judge", action="store_true", help="use the Observer's LLM judge even with --no-llm")
    a = ap.parse_args()
    save = not a.no_save
    mem = get_memory(a.memory or ("db" if save else "json"))
    kw = dict(source=a.source, contract_method=a.method, memory=mem, save=save, register=a.register,
              refresh=a.refresh, observer=not a.no_observer, judge=(a.judge or not a.no_llm))

    if not a.eval:
        res = run_pipeline(a.set, explain=not a.no_llm, **kw)
        print(f"Pipeline {a.set}: vendor {res.vendor_id} | {res.latency_ms} ms | "
              f"extraction citations {res.extraction_citations.get('valid')}/{res.extraction_citations.get('checked')}")
        show_report(res.reconciler, a.set, RECON_TYPES)
        show_report(res.fraud, a.set, FRAUD_TYPES)
        lab = load_labels(a.set)
        if res.observer:
            o = res.observer
            print(f"\nObserver: verified {o.verified}, unverified {o.unverified}, rejected {o.rejected} "
                  f"| LLM judge: {'yes' if o.llm_used else 'no'} ({o.judged} judged, {o.judge_retries} second opinions)")
        r = res.risk
        print(f"\nRisk: score {r.score}/100 -> tier {r.tier.upper()} (sign-off: {r.required_role})"
              + (f" | overrides: {'; '.join(r.overrides)}" if r.overrides else ""))
        print(f"Route: {res.preliminary_route} | gold must_route_to_human={lab['must_route_to_human']}")
        if res.run_id:
            check_db(res.run_id)
        return

    rec, fr = Scorer(RECON_TYPES), Scorer(FRAUD_TYPES)
    route_ok = false_approvals = 0
    obs_tot = {"verified": 0, "unverified": 0, "rejected": 0}
    sets = sets_for(a.split, a.n)
    failed: dict[str, str] = {}
    for sid in sets:
        try:
            res = run_pipeline(sid, explain=not a.no_llm, **kw)
        except Exception as e:  # noqa: BLE001  one bad set must not stop the batch
            failed[sid] = f"{type(e).__name__}: {str(e)[:300]}"
            print(f"  {sid}: ERROR {failed[sid]}")
            continue
        if res.observer:
            for k in obs_tot:
                obs_tot[k] += getattr(res.observer, k)
        rec.add(sid, res.reconciler)
        fr.add(sid, res.fraud)
        must = load_labels(sid)["must_route_to_human"]
        human = res.preliminary_route == "human_review"
        route_ok += human == must
        false_approvals += must and not human
        print(f"  {sid}: score {res.risk.score:>3} tier={res.risk.tier:<8} gold_human={must!s:<5} "
              f"findings={[f.check_name for f in res.findings if f.severity != 'info'] or 'none'}")
    r1 = rec.report("Reconciler")
    r2 = fr.report("Fraud agent")
    n = len(sets) - len(failed)
    print(f"\nObserver over all findings: {obs_tot}" if not a.no_observer else "\nObserver: OFF (ablation)")
    print(f"Routing agrees with gold on {route_ok}/{n} sets | false approvals (should be 0): {false_approvals}")
    if failed:
        print(f"FAILED sets ({len(failed)}), not scored - re-run them after fixing: {', '.join(failed)}")
    cfg = "no_observer" if a.no_observer else ("topk" if a.method == "topk" else "full")
    save_result(f"pipeline_{a.source}_{a.split}_{cfg}.json",
                {"reconciler": r1, "fraud": r2, "routing_agree": route_ok, "false_approvals": false_approvals,
                 "n": n, "failed": failed, "observer": obs_tot, "config": cfg})


if __name__ == "__main__":
    main()
