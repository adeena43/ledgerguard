"""Agent management CLI (the agent management layer: ledgerguard/registry.py). Same settings as the UI Agents page.

    python -m scripts.agents list                          # kind, version, enabled, model, breaker, tools
    python -m scripts.agents health                        # dependency checks per agent
    python -m scripts.agents stats [--days 7]              # calls / failures / avg + p95 latency / last error
    python -m scripts.agents calls extractor               # recent calls of one agent
    python -m scripts.agents card observer                 # A2A Agent Card (JSON)
    python -m scripts.agents disable fraud_agent           # optional agents are skipped -> forced review
    python -m scripts.agents enable fraud_agent
    python -m scripts.agents model extractor openai/gpt-oss-20b   # per-agent model override
    python -m scripts.agents model extractor default               # back to the .env model
    python -m scripts.agents threshold extractor 5         # circuit breaker threshold
    python -m scripts.agents reset extractor               # close an open circuit breaker (this process)
Changes are stored in Supabase (agent_registry) and recorded in audit_log as agent_config_changed.
"""
from __future__ import annotations

import argparse
import getpass
import json

from ledgerguard.a2a.protocol import agent_card
from ledgerguard.config import settings
from ledgerguard.registry import registry


def cmd_list() -> None:
    print(f"{'name':<15}{'kind':<13}{'version':<9}{'enabled':<9}{'required':<10}{'model':<30}{'breaker':<10}tools")
    for s in registry.list():
        model = registry.effective_model(s.name) or "-"
        if registry.model_for(s.name):
            model += " *"
        print(f"{s.name:<15}{s.kind:<13}{s.version:<9}{str(registry.is_enabled(s.name)):<9}{str(s.required):<10}"
              f"{model:<30}{registry.breaker_state(s.name):<10}{', '.join(s.tools) or ', '.join(k.id for k in s.skills)}")
    n = sum(s.is_agent for s in registry.list())
    print(f"\n{n} agents + {len(registry.list()) - n} service(s). * = model override. Settings store: "
          f"{settings.agent_config_store}. Transport: {settings.agent_transport}.")


def cmd_health() -> None:
    for s in registry.list():
        h = registry.health(s.name)
        ok = all(v == "ok" for v in h.values()) or h == {"dependencies": "none"}
        print(f"  {'OK  ' if ok else 'WARN'} {s.name:<15} " + ", ".join(f"{k}={v}" for k, v in h.items()))
    from ledgerguard.observability import enabled, status
    print(f"  {'OK  ' if enabled() else 'WARN'} {'langsmith':<15} tracing {status()}")


def cmd_stats(days: int) -> None:
    rows = registry.stats(days)
    if not rows:
        print("No agent calls recorded yet (run scripts.run_supervisor without --offline).")
    for r in rows:
        calls, ok = int(r["calls"]), int(r["ok"])
        print(f"  {r['agent']:<15} calls {calls:>5}  failed {calls - ok:>4}  success {100 * ok / calls:5.1f}%  "
              f"avg {r['avg_ms']:>7} ms  p95 {r['p95_ms']:>7} ms  last {str(r['last_call'])[:19]}"
              + (f"\n{'':18}last error: {r['last_error'][:110]}" if r.get("last_error") else ""))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=["list", "health", "card", "enable", "disable", "stats", "calls", "model",
                                        "threshold", "reset"])
    ap.add_argument("agent", nargs="?")
    ap.add_argument("value", nargs="?")
    ap.add_argument("--days", type=int, default=7)
    a = ap.parse_args()
    who = f"cli:{getpass.getuser()}"
    if a.command not in ("list", "health", "stats") and not a.agent:
        ap.error(f"{a.command} needs an agent name")
    if a.command == "list":
        cmd_list()
    elif a.command == "health":
        cmd_health()
    elif a.command == "stats":
        cmd_stats(a.days)
    elif a.command == "calls":
        for r in registry.recent_calls(a.agent, 20):
            print(f"  {str(r['ts'])[:19]}  {r['set_id'] or '-':<9} ok={r['ok']:<5} {r['ms']:>6} ms  "
                  f"{r['model'] or '-'}  {(r['error'] or '')[:70]}")
    elif a.command == "card":
        print(json.dumps(agent_card(registry.get(a.agent), settings.a2a_url, bool(settings.a2a_token)), indent=2))
    elif a.command in ("enable", "disable"):
        registry.set_enabled(a.agent, a.command == "enable", by=who)
        print(f"{a.agent}: enabled={registry.is_enabled(a.agent)}")
    elif a.command == "model":
        if not a.value:
            ap.error("model needs a model id or 'default'")
        registry.set_model(a.agent, None if a.value == "default" else a.value, by=who)
        print(f"{a.agent}: model={registry.effective_model(a.agent)}")
    elif a.command == "threshold":
        registry.set_breaker_threshold(a.agent, int(a.value or 3), by=who)
        print(f"{a.agent}: breaker threshold={registry.settings_for(a.agent).get('breaker_threshold')}")
    else:
        registry.reset_breaker(a.agent, by=who)
        print(f"{a.agent}: breaker {registry.breaker_state(a.agent)}")


if __name__ == "__main__":
    main()
