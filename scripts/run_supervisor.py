"""Step 11: the LangGraph Supervisor with pause/resume human approval.

Live (Supabase: runs/findings/approvals/audit_log + LangGraph checkpoints):
    python -m scripts.run_supervisor --set ATK-0001                         # pauses if a human is needed
    python -m scripts.run_supervisor --pending                              # audits waiting for a decision
    python -m scripts.run_supervisor --resume <run_id> --decision rejected --approver "Muneeb" --role senior --reason "..."
    python -m scripts.run_supervisor --set SET-0001                         # clean set: cleared automatically

Offline (no Groq / DB; in-memory checkpoints; a simulated human answers right away):
    python -m scripts.run_supervisor --set ATK-0001 --offline --answer-as senior --decision rejected
    python -m scripts.run_supervisor --eval --split all --offline          # all 120 sets through the graph

Other:
    python -m scripts.run_supervisor --graph                                 # Mermaid diagram of the graph
    python -m scripts.run_supervisor --set SET-0002 --transport a2a          # specialists over A2A (start scripts.a2a_server)
Add --judge for the Observer's LLM judge, --explain for LLM explanations.
"""
from __future__ import annotations

import argparse
import json

from ledgerguard.graph import audit_set, checkpointer, mermaid, resume_audit
from scripts.common import save_result, sets_for


def show_trace(out: dict) -> None:
    from ledgerguard import observability as obs
    if not obs.enabled():
        print(f"LangSmith: tracing is {obs.status()}")
        return
    if out.get("trace_id"):
        obs.flush()
        print(f"LangSmith trace: {obs.trace_url(out['trace_id']) or out['trace_id']}  ({obs.project_url()})")


def show(out: dict) -> None:
    print(f"\n=== SUPERVISOR | {out.get('set_id')} | run/thread {out['thread_id']} | status {out['status'].upper()}")
    print("Steps: " + " -> ".join(out["steps"]))
    if out.get("skipped"):
        print(f"Skipped agents: {out['skipped']}")
    if out.get("error"):
        print(f"ERROR: {out['error']}")
    r = out.get("risk")
    if r:
        print(f"Risk: score {r['score']} -> tier {r['tier'].upper()} (sign-off {r['required_role']})"
              + (f" | overrides: {'; '.join(r['overrides'])}" if r["overrides"] else ""))
    if out["status"] == "paused":
        req = out["approval_request"]
        if req.get("previous_answer_refused"):
            print(f"REFUSED previous answer: {req['previous_answer_refused']}")
        print(f"\nWAITING FOR HUMAN APPROVAL ({req['required_role']}) - invoice {req['invoice_number']}, "
              f"USD {req['invoice_total']:,.2f}")
        for f in req["findings"]:
            print(f"  - {f['severity'].upper():<6} {f['check']:<18} [{f['verification']}] {f['message'][:110]}")
        print(f"\nTo decide:\n  python -m scripts.run_supervisor --resume {out['thread_id']} --decision approved|rejected "
              f"--approver \"<name>\" --role {req['required_role']} --reason \"<why>\"")
    elif out["status"] == "done":
        a = out.get("approval") or {}
        print(f"Decision: {out['decision'].upper()} | {a.get('action')} signed off by {a.get('approver')} "
              f"({a.get('role')})" + (f" - {a['reason']}" if a.get("reason") else ""))
        for act in out.get("actions", []):
            d = act.get("detail") or {}
            info = (f"USD {d['amount']:,.2f} -> {d.get('pay_to_bank')} {d.get('pay_to_account')} ({d.get('payment_ref')})"
                    if act.get("action") == "release_payment" and d.get("amount") is not None else
                    f"draft to {d.get('to')}" if act.get("action") == "notify_vendor" and d else act.get("reason") or "")
            print(f"MCP action: {act.get('action')} -> {str(act.get('status')).upper()} {info}")


def oracle_answer(out: dict, set_id: str, role: str | None, decision: str | None) -> dict:
    """Simulated human for offline runs: rejects sets that really have problems (from labels), approves the rest."""
    from ledgerguard.gold import load_labels
    need = out["approval_request"]["required_role"]
    d = decision or ("rejected" if load_labels(set_id)["must_route_to_human"] else "approved")
    return {"decision": d, "approver": "simulated-human", "role": role or need, "reason": "offline simulation"}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--set")
    ap.add_argument("--resume")
    ap.add_argument("--decision", choices=["approved", "rejected"])
    ap.add_argument("--approver", default="")
    ap.add_argument("--role", choices=["reviewer", "senior"])
    ap.add_argument("--reason", default="")
    ap.add_argument("--pending", action="store_true")
    ap.add_argument("--graph", action="store_true")
    ap.add_argument("--offline", action="store_true", help="gold inputs, no DB, in-memory checkpoints")
    ap.add_argument("--answer-as", choices=["reviewer", "senior"], help="offline: simulated human's role")
    ap.add_argument("--source", choices=["live", "gold"])
    ap.add_argument("--method", default="agent", choices=["agent", "topk"])
    ap.add_argument("--transport", choices=["local", "a2a"])
    ap.add_argument("--judge", action="store_true")
    ap.add_argument("--explain", action="store_true")
    ap.add_argument("--refresh", action="store_true",
                    help="ignore cached extraction / contract terms (re-run the LLM steps; visible in LangSmith)")
    ap.add_argument("--no-observer", action="store_true")
    ap.add_argument("--no-audit", action="store_true")
    ap.add_argument("--eval", action="store_true")
    ap.add_argument("--split", default="dev", choices=["dev", "test", "attack", "all"])
    ap.add_argument("--n", type=int, default=None)
    a = ap.parse_args()

    if a.graph:
        print(mermaid())
        return
    if a.pending:
        from ledgerguard.store import paused_runs
        rows = paused_runs()
        print(f"{len(rows)} audit(s) waiting for a human decision:")
        for r in rows:
            print(f"  {r['run_id']}  {r['set_id']:<9} score {r['risk_score']:>3}  tier {r['tier']:<8} since {r['started_at']}")
        return

    kind = "memory" if a.offline else "postgres"
    opts = dict(source=a.source or ("gold" if a.offline else "live"), contract_method=a.method, explain=a.explain,
                judge=a.judge, observer=not a.no_observer, audit_rate=0.0 if a.no_audit else None,
                save=not a.offline, memory="json" if a.offline else "db", transport=a.transport, refresh=a.refresh)

    with checkpointer(kind) as saver:
        if a.resume:
            if not (a.decision and a.approver and a.role):
                ap.error("--resume needs --decision, --approver and --role")
            out = resume_audit(a.resume, {"decision": a.decision, "approver": a.approver, "role": a.role,
                                          "reason": a.reason}, saver=saver)
            show(out)
            show_trace(out)
            return
        if a.set and not a.eval:
            out = audit_set(a.set, saver=saver, **opts)
            show(out)
            show_trace(out)
            if out["status"] == "paused" and a.offline:
                ans = oracle_answer(out, a.set, a.answer_as, a.decision)
                print(f"\n[offline] simulated human answers: {ans}")
                out = resume_audit(out["thread_id"], ans, saver=saver)
                show(out)
            return
        if not a.eval:
            ap.error("give --set, --resume, --pending, --graph or --eval")

        # ---- eval: every set through the graph; paused ones answered by the simulated human (offline)
        from ledgerguard.gold import load_labels
        stats = {"n": 0, "auto_cleared": 0, "paused": 0, "false_approvals": 0, "failed": 0, "decisions": {}}
        rows = []
        for sid in sets_for(a.split, a.n):
            out = audit_set(sid, saver=saver, **opts)
            must = load_labels(sid)["must_route_to_human"]
            stats["n"] += 1
            if out["status"] == "failed":
                stats["failed"] += 1
            elif out["status"] == "paused":
                stats["paused"] += 1
                if a.offline:
                    out = resume_audit(out["thread_id"], oracle_answer(out, sid, a.answer_as, a.decision), saver=saver)
            else:
                stats["auto_cleared"] += 1
                stats["false_approvals"] += must
            d = out.get("decision") or out["status"]
            stats["decisions"][d] = stats["decisions"].get(d, 0) + 1
            print(f"  {sid}: tier {(out.get('risk') or {}).get('tier', '-'):<8} -> {d:<9} gold_human={must}")
            rows.append({"set_id": sid, "status": out["status"], "decision": out.get("decision"),
                         "tier": (out.get("risk") or {}).get("tier"), "must_route_to_human": must})
        print(f"\n{json.dumps(stats, indent=2)}")
        save_result(f"supervisor_{opts['source']}_{a.split}.json", {**stats, "rows": rows})


if __name__ == "__main__":
    main()
