"""AGENT MANAGEMENT LAYER: one registry for every LedgerGuard agent.

v2 (management layer): settings in Supabase `agent_registry` (enabled, model override, breaker threshold;
shared by UI / CLI / A2A / MCP processes, every change audit-logged), per-agent model override, circuit
breaker (pause an agent after N consecutive failures), LangSmith span per call (agent:<name>), local JSON log,
persistent statistics (calls, failures, avg/p95 latency, last error) from audit_log. UI: ui/pages/5_Agents.py.

For each agent it holds: metadata (version, kind, model, tools, skills -> also published as its A2A Agent Card),
an enable/disable switch (data/agent_config.json, shared by all processes), health checks for its dependencies,
and a single `invoke()` entry point that
  * refuses disabled agents,
  * routes the call in-process ("local") or to the agent's A2A endpoint ("a2a"),
  * times it, counts successes/failures (in-process metrics), and
  * writes an `invoked` event to audit_log (persistent metrics: scripts.agents stats).

Every payload and result is a JSON-safe dict, so the same call works in-process and over A2A.
The LangGraph Supervisor (ledgerguard/graph.py) calls agents ONLY through this layer.
"""
from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

from .config import settings

CONFIG_FILE = settings.data_dir / "agent_config.json"


# ------------------------------------------------------------------ handlers (dict in -> dict out)
def _extractor(p: dict) -> dict:
    if p.get("source") == "gold":
        from .gold import extraction_from_gold
        x = extraction_from_gold(p["set_id"])
    else:
        from .pipeline import get_extraction
        x = get_extraction(p["set_id"], p.get("refresh", False))
    return {"extraction": x.model_dump(mode="json")}


def _contract_agent(p: dict) -> dict:
    if p.get("source") == "gold":
        from .gold import terms_from_gold
        return {"terms": terms_from_gold(p["vendor_id"]).model_dump(mode="json"), "citation_check": {"source": "gold"}}
    from .agents.contract_agent import get_contract_terms
    r = get_contract_terms(p["vendor_id"], p.get("method", "agent"), use_cache=not p.get("refresh", False))
    return {"terms": r.terms.model_dump(mode="json"), "citation_check": r.citation_check,
            "tool_calls": r.tool_calls, "cached": r.cached}


def _reconciler(p: dict) -> dict:
    from .agents.reconciler import run_reconciler
    from .schemas import ContractTerms, Extraction
    rep = run_reconciler(Extraction.model_validate(p["extraction"]), ContractTerms.model_validate(p["terms"]),
                         explain=p.get("explain", False))
    return {"report": rep.model_dump(mode="json")}


def _fraud(p: dict) -> dict:
    from .agents.fraud import run_fraud
    from .schemas import Extraction
    from .vendor_memory import get_memory
    rep = run_fraud(Extraction.model_validate(p["extraction"]), get_memory(p.get("memory", "db")),
                    explain=p.get("explain", False))
    return {"report": rep.model_dump(mode="json")}


def _observer(p: dict) -> dict:
    from .agents.observer import run_observer
    from .parsing import load_set
    from .schemas import Finding
    from .vendor_memory import get_memory
    fs = [Finding.model_validate(f) for f in p["findings"]]
    rep = run_observer(p["set_id"], p["vendor_id"], fs, load_set(p["set_id"]), get_memory(p.get("memory", "db")),
                       use_llm=p.get("use_llm", False))
    return {"report": rep.model_dump(mode="json"), "findings": [f.model_dump(mode="json") for f in fs]}


def _risk(p: dict) -> dict:
    from .risk import assess
    from .schemas import Finding
    r = assess([Finding.model_validate(f) for f in p["findings"]], p["set_id"], p.get("invoice_total", 0.0),
               p.get("extraction_check"), p.get("audit_rate"))
    return {"assessment": r.model_dump(mode="json")}


def _actions(p: dict) -> dict:
    from .mcp_client import call_tools
    return {"results": call_tools([(c[0], c[1]) for c in p["calls"]], p.get("mcp_transport"))}


# ------------------------------------------------------------------ agent specs
@dataclass
class Skill:
    id: str
    name: str
    description: str
    examples: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)


@dataclass
class AgentSpec:
    name: str
    title: str
    description: str
    kind: str                       # llm | hybrid (code detects, LLM explains/judges) | code | orchestrator
    version: str
    handler: Callable[[dict], dict] | None
    skills: list[Skill]
    tools: list[str] = field(default_factory=list)
    uses_llm: bool = False
    depends_on: list[str] = field(default_factory=list)   # groq | db | jina | docs | contract_index
    required: bool = True            # required -> disabling it stops audits; optional -> skipped + forced review
    is_agent: bool = True            # False for services (risk engine)

    @property
    def model(self) -> str | None:
        return settings.groq_model if self.uses_llm else None


SPECS: list[AgentSpec] = [
    AgentSpec("supervisor", "LedgerGuard Supervisor",
              "Plans the audit of one document set, routes work to the specialist agents, pauses for human "
              "approval by risk tier and records the decision.", "orchestrator", "1.0.0", None,
              [Skill("audit_set", "Audit a document set", "Run the full multi-agent audit for a PO + goods "
                     "receipt + invoice set; may return input-required for human approval.",
                     ['{"set_id": "SET-0002"}'], ["audit", "approval"])],
              tools=["all specialist agents (via registry / A2A)"], depends_on=["db", "docs"]),
    AgentSpec("extractor", "Extractor Agent",
              "Turns PO, goods receipt and invoice PDFs into validated records with a page+quote citation "
              "per field; copies (never follows) injected instructions.", "llm", "1.2.0", _extractor,
              [Skill("extract_set", "Extract a document set", "Structured, cited records for one set.",
                     ['{"set_id": "SET-0002"}'], ["extraction", "citations"])],
              uses_llm=True, depends_on=["groq", "docs"]),
    AgentSpec("contract_agent", "Contract Agent",
              "Agentic RAG over vendor contracts and amendments: dated prices, payment terms, discount and "
              "bank-change rule, each cited.", "llm", "1.2.0", _contract_agent,
              [Skill("contract_terms", "Dated contract terms", "Collect a vendor's dated contract terms.",
                     ['{"vendor_id": "V002"}'], ["rag", "contracts"])],
              tools=["list_contracts", "check_amendments", "read_clause", "search_clauses"], uses_llm=True,
              depends_on=["groq", "db", "jina", "contract_index"]),
    AgentSpec("reconciler", "Reconciler Agent",
              "Three-way match + contract compliance with deterministic, unit-tested checks; the LLM only "
              "explains findings.", "hybrid", "1.0.0", _reconciler,
              [Skill("reconcile", "Reconcile documents", "Find quantity, price, rate, discount, terms and "
                     "arithmetic discrepancies.", [], ["three-way-match"])],
              uses_llm=True, depends_on=[]),
    AgentSpec("fraud_agent", "Fraud Agent",
              "Time-aware vendor memory: bank changes, look-alike vendors, duplicates, prompt injection.",
              "hybrid", "1.0.0", _fraud,
              [Skill("fraud_signals", "Fraud signals", "Raise fraud/security signals with DB evidence.", [],
                     ["fraud", "vendor-memory"])],
              uses_llm=True, depends_on=["db"], required=False),
    AgentSpec("observer", "Observer Agent",
              "Independent verification of every finding: span + value checks in code, then an LLM support "
              "judge with one second opinion.", "hybrid", "1.0.0", _observer,
              [Skill("verify_findings", "Verify findings", "Mark each finding verified/unverified/rejected.",
                     [], ["verification", "llm-judge"])],
              uses_llm=True, depends_on=["docs", "db"], required=False),
    AgentSpec("risk_engine", "Risk Engine",
              "0-100 risk score, auto/review/escalate tiers, hard overrides, audit sample (pure code).",
              "code", "1.0.0", _risk,
              [Skill("assess_risk", "Assess risk", "Score and tier a set's findings.", [], ["risk"])],
              is_agent=False),
    AgentSpec("action_server", "MCP Action Server",
              "Executes decisions through the LedgerGuard MCP server: simulated payment release / hold and vendor "
              "e-mail drafts. Every action needs a matching approval record (checked by the server itself).",
              "code", "1.0.0", _actions,
              [Skill("execute_decision", "Execute a decision", "release_payment, or hold_payment + notify_vendor, "
                     "over MCP.", [], ["mcp", "actions"])],
              tools=["release_payment", "hold_payment", "notify_vendor", "list_pending_approvals", "get_run",
                     "vendor_profile"], depends_on=["db", "mcp"], required=False, is_agent=False),
]


# ------------------------------------------------------------------ registry
class AgentDisabled(RuntimeError):
    pass


class CircuitOpen(AgentDisabled):
    """The agent failed `breaker_threshold` times in a row; calls are refused until the cool-down ends."""


BREAKER_COOLDOWN_S = 120
DEFAULT_BREAKER_THRESHOLD = 3
_CACHE_TTL_S = 5


class AgentRegistry:
    def __init__(self, specs: list[AgentSpec] | None = None):
        self._specs = {s.name: s for s in (specs or SPECS)}
        self._lock = threading.Lock()
        self.a2a_client = None          # created on first A2A call (tests inject one)
        self._cfg_cache: tuple[float, dict] = (0.0, {})
        self.metrics: dict[str, dict[str, Any]] = {
            n: {"calls": 0, "ok": 0, "failed": 0, "total_ms": 0, "last_error": None, "last_called": None,
                "consecutive_failures": 0, "opened_at": None}
            for n in self._specs}

    # ---- catalogue
    def get(self, name: str) -> AgentSpec:
        if name not in self._specs:
            raise KeyError(f"unknown agent {name!r}; known: {', '.join(self._specs)}")
        return self._specs[name]

    def list(self) -> list[AgentSpec]:
        return list(self._specs.values())

    # ---- settings: database table agent_registry (shared by every process), JSON file as fallback/offline
    def _store(self) -> str:
        return settings.agent_config_store

    def _file_config(self) -> dict:
        try:
            return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return {}

    def _config(self) -> dict:
        if self._store() != "db":
            return self._file_config()
        ts, cached = self._cfg_cache
        if time.time() - ts < _CACHE_TTL_S:
            return cached
        try:
            from .db import fetch_all
            rows = fetch_all("select name, enabled, model, breaker_threshold, notes, updated_by, updated_at "
                             "from agent_registry")
            cfg = {r["name"]: {k: v for k, v in r.items() if k != "name"} for r in rows}
        except Exception:  # noqa: BLE001  DB not reachable / not migrated -> local file
            cfg = self._file_config()
        self._cfg_cache = (time.time(), cfg)
        return cfg

    def settings_for(self, name: str) -> dict:
        self.get(name)
        return self._config().get(name, {})

    def _update(self, name: str, by: str, **fields: Any) -> None:
        self.get(name)
        before = self.settings_for(name)
        if self._store() == "db":
            try:
                from .db import execute
                cols = ["name", *fields, "updated_by"]
                vals = [name, *fields.values(), by]
                sets = ", ".join(f"{c}=excluded.{c}" for c in [*fields, "updated_by"])
                execute(f"insert into agent_registry ({', '.join(cols)}) values ({', '.join(['%s'] * len(cols))}) "
                        f"on conflict (name) do update set {sets}, updated_at=now()", tuple(vals))
            except Exception:  # noqa: BLE001
                self._update_file(name, by, fields)
        else:
            self._update_file(name, by, fields)
        self._cfg_cache = (0.0, {})
        event = {"agent": name, "changes": fields, "by": by, "before": {k: before.get(k) for k in fields}}
        self._admin_event("agent_config_changed", event)

    def _admin_event(self, event: str, payload: dict) -> None:
        """Settings changes go to the audit log (db store) or only to the local log file (file store / offline)."""
        try:
            if self._store() == "db":
                from .audit import log_event
                log_event("admin", event, payload)
            else:
                from .logs import log
                log(event, actor="admin", **payload)
        except Exception:  # noqa: BLE001
            pass

    def _update_file(self, name: str, by: str, fields: dict) -> None:
        cfg = self._file_config()
        cfg.setdefault(name, {}).update(fields)
        cfg[name]["updated_by"] = by
        cfg[name]["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
        CONFIG_FILE.write_text(json.dumps(cfg, indent=2, default=str), encoding="utf-8")

    def is_enabled(self, name: str) -> bool:
        v = self.settings_for(name).get("enabled", True)
        return v is None or bool(v)

    def set_enabled(self, name: str, enabled: bool, by: str = "cli") -> None:
        if name in ("supervisor", "extractor", "reconciler", "contract_agent", "risk_engine") and not enabled:
            print(f"  note: {name} is required; audits will fail while it is disabled")
        self._update(name, by, enabled=enabled)

    def model_for(self, name: str) -> str | None:
        """Model override for an LLM agent (None = default from .env)."""
        return self.settings_for(name).get("model") or None

    def set_model(self, name: str, model: str | None, by: str = "cli") -> None:
        if not self.get(name).uses_llm:
            raise ValueError(f"{name} does not use an LLM")
        self._update(name, by, model=model or None)

    def effective_model(self, name: str) -> str | None:
        spec = self.get(name)
        return (self.model_for(name) or spec.model) if spec.uses_llm else None

    def set_breaker_threshold(self, name: str, threshold: int, by: str = "cli") -> None:
        self._update(name, by, breaker_threshold=max(1, int(threshold)))

    # ---- circuit breaker (per process)
    def _threshold(self, name: str) -> int:
        try:
            return max(1, int(self.settings_for(name).get("breaker_threshold") or DEFAULT_BREAKER_THRESHOLD))
        except (TypeError, ValueError):
            return DEFAULT_BREAKER_THRESHOLD

    def breaker_state(self, name: str) -> str:
        m = self.metrics[name]
        thr = self._threshold(name)
        if m["consecutive_failures"] < thr:
            return "closed"
        if m["opened_at"] and time.time() - m["opened_at"] < BREAKER_COOLDOWN_S:
            return "open"
        return "half-open"          # cool-down over: the next call is a trial

    def reset_breaker(self, name: str, by: str = "cli") -> None:
        with self._lock:
            self.metrics[name]["consecutive_failures"] = 0
            self.metrics[name]["opened_at"] = None
        self._admin_event("agent_breaker_reset", {"agent": name, "by": by})

    def is_available(self, name: str) -> bool:
        """Enabled AND circuit not open: the Supervisor skips unavailable optional agents (-> forced review)."""
        return self.is_enabled(name) and self.breaker_state(name) != "open"

    # ---- health
    def health(self, name: str) -> dict[str, str]:
        out = {}
        for dep in self.get(name).depends_on + (["groq"] if self.get(name).uses_llm else []):
            out[dep] = _check(dep)
        return out or {"dependencies": "none"}

    # ---- invocation
    def invoke(self, name: str, payload: dict, *, run_id: str | None = None, set_id: str | None = None,
               save: bool = False, transport: str | None = None) -> dict:
        spec = self.get(name)
        if not self.is_enabled(name):
            raise AgentDisabled(f"agent {name} is disabled (scripts.agents enable {name})")
        if self.breaker_state(name) == "open":
            m = self.metrics[name]
            raise CircuitOpen(f"agent {name} failed {m['consecutive_failures']} times in a row (last: "
                              f"{(m['last_error'] or '')[:150]}); calls paused for {BREAKER_COOLDOWN_S}s - "
                              "reset it on the Agents page or with: python -m scripts.agents reset " + name)
        transport = transport or settings.agent_transport
        model = self.model_for(name) if spec.uses_llm else None

        def run(p: dict) -> dict:
            if transport == "a2a":
                if self.a2a_client is None:
                    from .a2a.client import A2AClient
                    self.a2a_client = A2AClient()
                return self.a2a_client.call(name, p)
            if spec.handler is None:
                raise RuntimeError(f"{name} has no local handler")
            from .llm import model_override
            with model_override(model):
                return spec.handler(p)

        from .observability import traced_call
        tags = [f"agent:{name}", f"kind:{spec.kind}", f"v{spec.version}", f"transport:{transport}"]
        meta = {"agent": name, "version": spec.version, "kind": spec.kind, "transport": transport,
                "model": model or spec.model, "set_id": set_id, "db_run_id": run_id}
        t0 = time.perf_counter()
        err = None
        try:
            return traced_call(name, run, payload, tags=tags, metadata=meta)
        except Exception as e:
            err = f"{type(e).__name__}: {str(e)[:300]}"
            raise
        finally:
            ms = int((time.perf_counter() - t0) * 1000)
            with self._lock:
                m = self.metrics[name]
                m["calls"] += 1
                m["ok" if err is None else "failed"] += 1
                m["total_ms"] += ms
                m["last_called"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                if err:
                    m["last_error"] = err
                    m["consecutive_failures"] += 1
                    thr = self._threshold(name)
                    if m["consecutive_failures"] >= thr:
                        m["opened_at"] = time.time()          # (re)open the circuit
                else:
                    m["consecutive_failures"] = 0
                    m["opened_at"] = None
            from .logs import log
            log("agent_invoked", agent=name, ms=ms, ok=err is None, error=err, transport=transport,
                model=model or spec.model, set_id=set_id, run_id=run_id)
            if save:
                from .audit import log_event
                log_event(name, "invoked", {"ms": ms, "ok": err is None, "error": err, "transport": transport,
                                            "version": spec.version, "model": model or spec.model},
                          run_id=run_id, set_id=set_id)

    # ---- persistent statistics (audit_log 'invoked' events)
    def stats(self, days: int = 7) -> list[dict]:
        from .db import fetch_all
        return fetch_all(
            "select actor as agent, count(*) as calls, "
            "sum(case when payload->>'ok' = 'true' then 1 else 0 end) as ok, "
            "round(avg((payload->>'ms')::numeric)) as avg_ms, "
            "round(percentile_cont(0.95) within group (order by (payload->>'ms')::numeric)::numeric) as p95_ms, "
            "max(ts) as last_call, "
            "(array_agg(payload->>'error' order by ts desc) filter (where payload->>'ok' = 'false'))[1] as last_error "
            "from audit_log where event = 'invoked' and ts > now() - make_interval(days => %s) "
            "group by actor order by actor", (days,))

    def recent_calls(self, name: str, limit: int = 20) -> list[dict]:
        from .db import fetch_all
        return fetch_all("select ts, set_id, run_id, payload->>'ms' as ms, payload->>'ok' as ok, "
                         "payload->>'model' as model, payload->>'transport' as transport, payload->>'error' as error "
                         "from audit_log where event='invoked' and actor=%s order by ts desc limit %s", (name, limit))


_health_cache: dict[str, str] = {}


def _check(dep: str) -> str:
    if dep in _health_cache:
        return _health_cache[dep]
    try:
        if dep == "groq":
            res = "ok" if settings.groq_api_key else "missing GROQ_API_KEY"
        elif dep == "jina":
            res = "ok" if settings.jina_api_key else "missing JINA_API_KEY"
        elif dep == "docs":
            res = "ok" if (settings.data_dir / "manifest.json").exists() else "no data/ (run scripts.generate_data)"
        elif dep == "db":
            from .db import fetch_one
            fetch_one("select 1 as ok")
            res = "ok"
        elif dep == "mcp":
            import importlib.util
            res = "ok" if importlib.util.find_spec("mcp") else "mcp package not installed"
        elif dep == "langsmith":
            from .observability import enabled, status
            res = "ok" if enabled() else status()
        elif dep == "contract_index":
            from .db import fetch_one
            r = fetch_one("select count(*) as n from contracts k where not exists "
                          "(select 1 from contract_chunks c where c.contract_id = k.contract_id)")
            res = "ok" if r["n"] == 0 else f"{r['n']} contract(s) not indexed"
        else:
            res = "unknown dependency"
    except Exception as e:  # noqa: BLE001
        res = f"error: {type(e).__name__}"
    _health_cache[dep] = res
    return res


registry = AgentRegistry()
