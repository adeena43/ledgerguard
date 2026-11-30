import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import streamlit as st  # noqa: E402

from ui.common import guard_db, page, table  # noqa: E402
from ui.feedback import busy, show_error  # noqa: E402

page("Agents", "🤖")
from ledgerguard.config import settings  # noqa: E402
from ledgerguard.registry import BREAKER_COOLDOWN_S, registry  # noqa: E402

st.title("Agents — management layer")
st.caption("Every agent is called only through this registry: it refuses disabled agents, routes calls (local or "
           "A2A), applies the per-agent model, stops calling an agent that keeps failing (circuit breaker), traces "
           "each call in LangSmith and records it in the audit log. Settings are stored in Supabase "
           f"(`agent_registry`) and shared by every process. Store: **{settings.agent_config_store}**.")
user = st.session_state.get("user") or "ui"

days = st.radio("Statistics window", [1, 7, 30], index=1, horizontal=True, format_func=lambda d: f"last {d} day(s)")
stats = {r["agent"]: r for r in guard_db(lambda: registry.stats(days))}
BREAKER = {"closed": "🟢 closed", "half-open": "🟡 half-open", "open": "🔴 OPEN"}
rows = []
for s in registry.list():
    st_ = stats.get(s.name, {})
    calls, ok = int(st_.get("calls") or 0), int(st_.get("ok") or 0)
    override = registry.model_for(s.name) if s.uses_llm else None
    rows.append({"agent": s.name, "kind": s.kind, "version": s.version,
                 "enabled": "✅" if registry.is_enabled(s.name) else "⛔ disabled",
                 "required": "required" if s.required else "optional",
                 "model": (f"{override} (override)" if override else (s.model or "-")),
                 "breaker": BREAKER[registry.breaker_state(s.name)],
                 "calls": calls, "failed": calls - ok,
                 "success %": round(100 * ok / calls, 1) if calls else None,
                 "avg ms": st_.get("avg_ms"), "p95 ms": st_.get("p95_ms"), "last call": st_.get("last_call")})
table(rows)
st.caption("Optional agents that are disabled or have an open breaker are skipped, and the set is forced to human "
           "review. Required agents that are unavailable make the audit fail fast with a clear reason.")

# ------------------------------------------------------------------ one agent
name = st.selectbox("Manage agent", [s.name for s in registry.list()])
spec = registry.get(name)
left, right = st.columns([3, 2])
with left:
    st.markdown(f"### {spec.title} `v{spec.version}`")
    st.write(spec.description)
    st.markdown(f"**Kind:** {spec.kind} · **Required:** {spec.required} · "
                f"**Tools:** {', '.join(spec.tools) or '-'} · **Skills:** {', '.join(k.id for k in spec.skills)}")
    if st.button("Run health check", key="health"):
        from ledgerguard import registry as reg_mod
        reg_mod._health_cache.clear()
        try:
            with busy(f"Checking {name}'s dependencies (database, Groq, MCP …) …"):
                h = registry.health(name)
        except Exception as e:  # noqa: BLE001
            show_error(e, f"checking {name}")
            h = {}
        for dep, res in h.items():
            (st.success if res in ("ok", "none") else st.error)(f"{dep}: {res}")
    st.markdown("#### Recent calls")
    table(guard_db(lambda: registry.recent_calls(name, 15)))
with right:
    st.markdown("#### Settings")
    cfg = registry.settings_for(name)
    with st.form("agent_settings"):
        enabled = st.toggle("Enabled", value=registry.is_enabled(name),
                            help="Required agents: audits fail while disabled. Optional: skipped + forced review.")
        model_choice = None
        if spec.uses_llm:
            opts = ["(default from .env)"] + list(dict.fromkeys(m for m in (settings.groq_model, settings.groq_fast_model,
                                                                             settings.groq_fallback_model) if m))
            cur = registry.model_for(name)
            if cur and cur not in opts:
                opts.append(cur)
            model_choice = st.selectbox("Model", opts, index=opts.index(cur) if cur in opts else 0)
            custom = st.text_input("…or another Groq model id", "")
        threshold = st.number_input("Circuit breaker: consecutive failures before pausing", 1, 20,
                                    int(cfg.get("breaker_threshold") or 3))
        if st.form_submit_button("Save settings", type="primary"):
            try:
                with busy("Saving the settings …"):
                    if enabled != registry.is_enabled(name):
                        registry.set_enabled(name, enabled, by=user)
                    if spec.uses_llm:
                        new_model = custom.strip() or (None if model_choice.startswith("(default") else model_choice)
                        if new_model != registry.model_for(name):
                            registry.set_model(name, new_model, by=user)
                    if int(threshold) != int(cfg.get("breaker_threshold") or 3):
                        registry.set_breaker_threshold(name, int(threshold), by=user)
                st.success("Saved (recorded in the audit log as agent_config_changed).")
                st.rerun()
            except Exception as e:  # noqa: BLE001
                show_error(e, f"saving the settings of {name}")
    if cfg.get("updated_by"):
        st.caption(f"Last changed by {cfg.get('updated_by')} at {str(cfg.get('updated_at'))[:19]}")

    m = registry.metrics[name]
    state = registry.breaker_state(name)
    st.markdown(f"#### Circuit breaker: {BREAKER[state]}")
    st.caption(f"In this app process: {m['consecutive_failures']} consecutive failure(s); pauses "
               f"{BREAKER_COOLDOWN_S}s after the threshold, then allows one trial call.")
    if m.get("last_error"):
        st.warning(f"Last error: {m['last_error'][:300]}")
    if state != "closed" and st.button("Reset breaker"):
        registry.reset_breaker(name, by=user)
        st.rerun()
    with st.expander("A2A Agent Card"):
        from ledgerguard.a2a.protocol import agent_card
        st.code(json.dumps(agent_card(spec, settings.a2a_url, bool(settings.a2a_token)), indent=2), language="json")
