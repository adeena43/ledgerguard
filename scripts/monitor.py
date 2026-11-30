"""Monitoring summary in the terminal: operations from Supabase + traces and LLM usage from LangSmith.

    python -m scripts.monitor              # last 7 days
    python -m scripts.monitor --days 1
"""
from __future__ import annotations

import argparse

from ledgerguard import observability as obs
from ledgerguard.app_service import monitoring
from ledgerguard.registry import registry


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=7)
    a = ap.parse_args()
    m = monitoring(a.days)
    print(f"=== Operations, last {a.days} day(s)")
    for r in m["per_day"]:
        print(f"  {r['day']}  runs {r['runs']:>4}  auto-cleared {r['auto_cleared']:>4}  to humans {r['to_humans']:>4}  "
              f"failed {r['failed']:>3}")
    print("  tiers:     " + ", ".join(f"{r['tier']} {r['runs']}" for r in m["tiers"]))
    print("  decisions: " + ", ".join(f"{r['decision']} {r['runs']}" for r in m["decisions"]))
    print("  findings:  " + ", ".join(f"{r['check_name']} {r['findings']}" for r in m["findings"]))
    print("  MCP:       " + ", ".join(f"{r['action']} {r['status']} {r['n']}" for r in m["actions"]))
    print("\n=== Agents (audit_log)")
    for r in registry.stats(a.days):
        calls, ok = int(r["calls"]), int(r["ok"])
        print(f"  {r['agent']:<15} calls {calls:>5}  failed {calls - ok:>4}  avg {r['avg_ms']} ms  p95 {r['p95_ms']} ms")
    print("\n=== LangSmith")
    if not obs.enabled():
        print("  tracing off (LANGSMITH_TRACING / LANGSMITH_API_KEY)")
        return
    for t in obs.recent_traces(10):
        print(f"  {str(t.get('start'))[:19]}  {t.get('name', ''):<22} {t.get('status', ''):<8} "
              f"{t.get('latency_s')}s  tokens {t.get('tokens')}  {t.get('error', '')}")
    for model, s in obs.llm_usage(300).items():
        print(f"  model {model}: {s}")


if __name__ == "__main__":
    main()
