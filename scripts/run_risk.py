"""Step 10: risk score, tiers and hard overrides on top of the full agent pipeline (no DB writes).

    python -m scripts.run_risk --set ATK-0001 --source gold        # score breakdown for one set, offline
    python -m scripts.run_risk --eval --split all --source gold    # all 120 sets, offline (perfect inputs)
    python -m scripts.run_risk --eval --split dev                  # live agents (cached), no Groq if cached
    python -m scripts.run_risk --eval --split all --source gold --no-audit   # without the 5% audit sample

Metrics (proposal Objective 8), each with a 95% Wilson confidence interval:
  false approvals   sets that needed a human but were auto-cleared       (target 0)
  human workload    share of sets routed to a reviewer or senior
  fraud escalation  sets with a fraud signal / injection / duplicate that reached a SENIOR
  clean auto-clear  clean sets the system cleared without a human
"""
from __future__ import annotations

import argparse
from collections import Counter

from ledgerguard.gold import load_labels
from ledgerguard.pipeline import run_pipeline
from ledgerguard.stats import fmt_rate, wilson
from ledgerguard.vendor_memory import get_memory
from scripts.common import save_result, sets_for


def needs_senior(labels: dict) -> bool:
    return bool(labels["fraud_signals"] or labels["injection"]
                or any(d["type"] == "duplicate" for d in labels["discrepancies"]))


def show(res) -> None:
    r = res.risk
    print(f"\n=== RISK | {res.set_id} | score {r.score}/100 -> score tier {r.score_tier.upper()} -> "
          f"FINAL TIER {r.tier.upper()} (sign-off: {r.required_role})")
    print("Score components:")
    for reason, pts in r.components or [("no findings", 0)]:
        print(f"  {pts:>+4}  {reason}")
    print("Hard overrides:" if r.overrides else "Hard overrides: none")
    for o in r.overrides:
        print(f"   -  {o}")
    lab = load_labels(res.set_id)
    print(f"Gold: must_route_to_human={lab['must_route_to_human']}, fraud/injection/duplicate={needs_senior(lab)}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", default="ATK-0001")
    ap.add_argument("--source", default="live", choices=["live", "gold"])
    ap.add_argument("--memory", default=None, choices=["db", "json"])
    ap.add_argument("--eval", action="store_true")
    ap.add_argument("--split", default="dev", choices=["dev", "test", "attack", "all"])
    ap.add_argument("--n", type=int, default=None)
    ap.add_argument("--judge", action="store_true", help="Observer LLM judge (Groq)")
    ap.add_argument("--no-audit", action="store_true", help="disable the random audit sample")
    a = ap.parse_args()
    mem = get_memory(a.memory or ("json" if a.source == "gold" else "db"))
    kw = dict(source=a.source, memory=mem, save=False, explain=False, judge=a.judge,
              audit_rate=0.0 if a.no_audit else None)

    if not a.eval:
        show(run_pipeline(a.set, **kw))
        return

    tiers = Counter()
    n = need = false_appr = human = senior_need = senior_got = clean = clean_auto = sampled = 0
    unnecessary = 0
    rows, failed = [], {}
    for sid in sets_for(a.split, a.n):
        try:
            res = run_pipeline(sid, **kw)
        except Exception as e:  # noqa: BLE001
            failed[sid] = f"{type(e).__name__}: {str(e)[:200]}"
            print(f"  {sid}: ERROR {failed[sid]}")
            continue
        r, lab = res.risk, load_labels(sid)
        n += 1
        tiers[r.tier] += 1
        must = lab["must_route_to_human"]
        is_human = r.tier != "auto"
        need += must
        false_appr += must and not is_human
        human += is_human
        unnecessary += (not must) and is_human
        sampled += r.audit_sampled
        if needs_senior(lab):
            senior_need += 1
            senior_got += r.tier == "escalate"
        if lab["is_clean"]:
            clean += 1
            clean_auto += r.tier == "auto"
        flag = "FALSE APPROVAL" if must and not is_human else ""
        print(f"  {sid}: score {r.score:>3} -> {r.tier:<8} gold_human={must!s:<5} {flag}"
              f"{' (audit sample)' if r.audit_sampled else ''}")
        rows.append({"set_id": sid, "score": r.score, "tier": r.tier, "must_route_to_human": must,
                     "overrides": r.overrides, "audit_sampled": r.audit_sampled})

    print(f"\nTiers over {n} sets: {dict(tiers)}")
    print(f"  False approvals (needed a human, auto-cleared): {fmt_rate(false_appr, need)}")
    print(f"  Human workload (sent to reviewer/senior):        {fmt_rate(human, n)}")
    print(f"     of which unnecessary (clean, sent to a human): {unnecessary} ({sampled} by the random audit sample)")
    print(f"  Fraud/injection/duplicate sets escalated to a senior: {fmt_rate(senior_got, senior_need)}")
    print(f"  Clean sets auto-cleared:                         {fmt_rate(clean_auto, clean)}")
    if failed:
        print(f"FAILED sets ({len(failed)}): {', '.join(failed)}")
    save_result(f"risk_{a.source}_{a.split}{'_noaudit' if a.no_audit else ''}.json", {
        "n": n, "tiers": dict(tiers),
        "false_approvals": {"k": false_appr, "n": need, "ci95": wilson(false_appr, need)},
        "human_workload": {"k": human, "n": n, "ci95": wilson(human, n), "unnecessary": unnecessary,
                           "audit_sampled": sampled},
        "fraud_escalated": {"k": senior_got, "n": senior_need, "ci95": wilson(senior_got, senior_need)},
        "clean_auto_cleared": {"k": clean_auto, "n": clean, "ci95": wilson(clean_auto, clean)},
        "failed": failed, "rows": rows})


if __name__ == "__main__":
    main()
