"""LangSmith observability for LedgerGuard (proposal: logging and monitoring).

* Trace structure:  audit:<set_id> (root, one per audit / resume)  ->  graph nodes  ->  agent:<name> (every
  registry call, with agent version, model, transport, set/run ids as metadata and tags)  ->  LLM calls.
* Every audit's root trace id is stored in runs.trace_id, so the UI links a run to its trace.
* Human decisions and final outcomes are sent back as LangSmith FEEDBACK on that trace (human_decision,
  risk_tier, auto_cleared, observer_rejected ...), so traces can be filtered and evaluated by outcome.
* Bank-account numbers are masked in everything we send ourselves (agent call inputs/outputs, feedback, logs).
* Inside each agent, every deterministic step has its own span too (PDF parsing, prompt-injection scan, cache
  hits, contract retrieval + embeddings, citation checks, the reconciler / fraud check tables, Observer
  verification per finding, risk scoring, Groq rate-limit waits), and MCP tool calls are traced on both sides
  (client span `mcp:<tool>` + server span `mcp_server:<tool>`, joined by propagating the trace headers into the
  MCP subprocess; A2A calls propagate them over HTTP the same way).
* LLM prompts/outputs are sent through a LangSmith client whose anonymizer masks bank-account numbers.
Every function degrades to a no-op when LangSmith is off or unreachable: observability never breaks an audit.
"""
from __future__ import annotations

import atexit
import contextlib
import contextvars
import json
import os
import re
import uuid
from functools import lru_cache, wraps
from typing import Any, Callable, Iterator

from .config import settings

TRACE_HEADERS_ENV = "LEDGERGUARD_TRACE_HEADERS"   # parent trace for child processes (MCP server)
_IN_SCOPE: contextvars.ContextVar[bool] = contextvars.ContextVar("ledgerguard_trace_scope", default=False)

_IBAN = re.compile(r"\b([A-Z]{2}\d{2}(?:\s?[A-Z0-9]{4}){2,7}(?:\s?[A-Z0-9]{1,4})?)\b")


def enabled() -> bool:
    return bool(settings.langsmith_tracing and settings.langsmith_api_key)


def status() -> str:
    """Why tracing is on/off, in one line (UI, scripts.agents health, verify_env)."""
    if not settings.langsmith_api_key:
        return "off: LANGSMITH_API_KEY is empty in .env"
    if not settings.langsmith_tracing:
        return "off: add LANGSMITH_TRACING=true to .env (then restart the app / script)"
    return f"on: project '{settings.langsmith_project}' at {settings.langsmith_endpoint}"


# ------------------------------------------------------------------ redaction
def _mask(m: re.Match) -> str:
    raw = re.sub(r"\s", "", m.group(1))
    return f"{raw[:4]} **** {raw[-4:]}"


def redact(obj: Any, _depth: int = 0) -> Any:
    """Mask IBAN-like bank account numbers anywhere in a (nested) structure."""
    if _depth > 25:
        return obj
    if isinstance(obj, str):
        return _IBAN.sub(_mask, obj)
    if isinstance(obj, dict):
        return {k: redact(v, _depth + 1) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [redact(v, _depth + 1) for v in obj]
    if hasattr(obj, "model_dump"):            # pydantic models (Extraction, Finding, ...): mask their fields too
        try:
            return redact(obj.model_dump(mode="json"), _depth + 1)
        except Exception:  # noqa: BLE001
            return obj
    return obj


# ------------------------------------------------------------------ client
def _anonymize(obj: Any) -> Any:
    try:
        return redact(obj)
    except Exception:  # noqa: BLE001
        return obj


@lru_cache(maxsize=1)
def client():
    """The LangSmith client used for ALL our traces (LangChain/LangGraph runs too, via tracing_context):
    its anonymizer masks bank-account numbers in every input/output it uploads, LLM prompts included."""
    from langsmith import Client
    if settings.langsmith_hide_raw:
        try:
            return Client(anonymizer=_anonymize)
        except TypeError:                     # very old langsmith without anonymizer support
            pass
    return Client()


@contextlib.contextmanager
def scope(parent: Any = None) -> Iterator[None]:
    """Wrap a whole audit (or any entry point): routes every nested trace (graph nodes, @traceable spans, LangChain
    LLM / tool runs) through client() into the configured project. parent: trace headers of a caller in another
    process (A2A, MCP), so this work shows up INSIDE the caller's trace."""
    if not enabled():
        yield
        return
    try:
        import langsmith
        kw: dict[str, Any] = {"project_name": settings.langsmith_project, "enabled": True, "client": client()}
        if parent:
            kw["parent"] = parent
        try:
            ctx = langsmith.tracing_context(**kw)
        except TypeError:                     # older langsmith: no client= argument
            kw.pop("client")
            ctx = langsmith.tracing_context(**kw)
    except Exception:  # noqa: BLE001
        yield
        return
    token = _IN_SCOPE.set(True)
    try:
        with ctx:
            yield
    finally:
        _IN_SCOPE.reset(token)


def in_trace() -> bool:
    """True inside an audit (scope()) or any other open LangSmith trace. Step spans are only recorded then, so
    e.g. parsing a PDF on the upload page does not create stray one-span traces."""
    if _IN_SCOPE.get():
        return True
    try:
        from langsmith.run_helpers import get_current_run_tree
        return get_current_run_tree() is not None
    except Exception:  # noqa: BLE001
        return False


def headers() -> dict | None:
    """Trace headers of the current span, to continue this trace in another process (A2A / MCP)."""
    if not enabled():
        return None
    try:
        from langsmith.run_helpers import get_current_run_tree
        rt = get_current_run_tree()
        return dict(rt.to_headers()) if rt is not None else None
    except Exception:  # noqa: BLE001
        return None


def headers_from_env() -> dict | None:
    raw = os.environ.get(TRACE_HEADERS_ENV)
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None


def flush() -> None:
    """Upload queued traces now (short-lived processes: CLI scripts, the MCP subprocess)."""
    if not enabled():
        return
    try:
        client().flush()
    except Exception:  # noqa: BLE001
        pass
    try:
        from langchain_core.tracers.langchain import wait_for_all_tracers
        wait_for_all_tracers()
    except Exception:  # noqa: BLE001
        pass


atexit.register(flush)


# ------------------------------------------------------------------ spans for code steps
def _unwrap(o: Any) -> Any:
    return o["output"] if isinstance(o, dict) and set(o) == {"output"} else o


def _safe(fn: Callable[[Any], Any] | None) -> Callable[[Any], dict]:
    def proc(x: Any) -> dict:
        try:
            out = fn(_unwrap(x)) if fn else x
        except Exception as e:  # noqa: BLE001   a summary bug must never break the step itself
            out = {"output": x, "summary_error": f"{type(e).__name__}: {e}"}
        out = redact(out)
        return out if isinstance(out, dict) else {"output": out}
    return proc


def step(name: str, run_type: str = "chain", *, inputs: Callable[[dict], Any] | None = None,
         outputs: Callable[[Any], Any] | None = None, tags: list[str] | None = None) -> Callable:
    """Decorator: a LangSmith span for one step of an agent (inputs/outputs summarised + redacted).
    run_type: chain | tool | retriever | embedding | parser | llm. Costs nothing when tracing is off."""
    def deco(fn: Callable) -> Callable:
        try:
            from langsmith import traceable
        except Exception:  # noqa: BLE001
            return fn
        try:
            traced = traceable(name=name, run_type=run_type, tags=tags or ["step"],
                               process_inputs=_safe(inputs), process_outputs=_safe(outputs))(fn)
        except TypeError:
            traced = traceable(name=name, run_type=run_type)(fn)

        @wraps(fn)
        def run(*a: Any, **k: Any) -> Any:
            return traced(*a, **k) if enabled() and in_trace() else fn(*a, **k)
        return run
    return deco


def mark(name: str, **info: Any) -> None:
    """A tiny span that only records a fact (e.g. 'cache hit: no LLM call made'), so the trace explains itself."""
    if not (enabled() and in_trace()):
        return
    try:
        step(name, "chain", outputs=lambda _: info)(lambda **_: None)(**{"note": name})
    except Exception:  # noqa: BLE001
        pass


def check_table(checks: list[str], findings: list[Any]) -> dict:
    """{check: 'pass' | [findings]} - every check the agent ran and what it found (span output)."""
    table: dict[str, Any] = {c: "pass" for c in checks}
    for f in findings:
        name = getattr(f, "check_name", None) or (f.get("check_name") if isinstance(f, dict) else str(f))
        sev = getattr(f, "severity", None) or (f.get("severity") if isinstance(f, dict) else "")
        msg = getattr(f, "message", None) or (f.get("message") if isinstance(f, dict) else "")
        entry = f"{sev}: {str(msg)[:160]}"
        table[name] = (table[name] if isinstance(table.get(name), list) else []) + [entry]
    return {"findings": len(findings), "checks": table}


def project_url() -> str:
    host = "https://eu.smith.langchain.com" if "eu." in settings.langsmith_endpoint else "https://smith.langchain.com"
    return f"{host}/ (project: {settings.langsmith_project})"


# ------------------------------------------------------------------ traces
def trace_config(set_id: str | None, db_run_id: str, phase: str, extra: dict | None = None) -> dict:
    """Pieces of a LangGraph/LangChain config: a fixed root run id (= LangSmith trace id), tags and metadata."""
    tid = uuid.uuid4()
    tags = ["ledgerguard", "supervisor", f"phase:{phase}"] + ([f"set:{set_id}"] if set_id else [])
    meta = {"set_id": set_id, "db_run_id": db_run_id, "phase": phase, "app_version": "ledgerguard-1.1",
            **(extra or {})}
    return {"run_id": tid, "tags": tags, "metadata": meta}


def traced_call(name: str, fn: Callable[[dict], dict], payload: dict, *, tags: list[str], metadata: dict) -> dict:
    """Run fn(payload) inside a LangSmith span 'agent:<name>' (inputs/outputs redacted). Exceptions are recorded
    on the span and re-raised."""
    if not enabled():
        return fn(payload)
    try:
        from langsmith import traceable
        try:
            wrapped = traceable(name=f"agent:{name}", run_type="chain", tags=tags, metadata=metadata,
                                process_inputs=_safe(None), process_outputs=_safe(None))(fn)
        except TypeError:   # older langsmith without process_inputs/process_outputs
            wrapped = traceable(name=f"agent:{name}", run_type="chain", tags=tags, metadata=metadata)(fn)
    except Exception:  # noqa: BLE001
        return fn(payload)
    return wrapped(payload)


def save_trace_id(db_run_id: str, trace_id: uuid.UUID) -> None:
    try:
        from .db import execute
        execute("update runs set trace_id=%s where run_id=%s", (str(trace_id), db_run_id))
    except Exception:  # noqa: BLE001
        pass


def run_trace_id(db_run_id: str) -> str | None:
    try:
        from .db import fetch_one
        r = fetch_one("select trace_id from runs where run_id=%s", (db_run_id,))
        return str(r["trace_id"]) if r and r.get("trace_id") else None
    except Exception:  # noqa: BLE001
        return None


_URLS: dict[str, str] = {}


def trace_url(trace_id: str) -> str | None:
    """Clickable LangSmith URL of a trace (None if tracing is off or the trace is not uploaded yet).
    Only found URLs are cached: a trace that is still uploading gets its link on the next page refresh."""
    if not enabled() or not trace_id:
        return None
    if trace_id in _URLS:
        return _URLS[trace_id]
    try:
        c = client()
        runs_api = getattr(c, "runs", None)          # langsmith >= 0.16: client.runs.retrieve (read_run deprecated)
        if runs_api is not None and hasattr(runs_api, "retrieve"):
            run = runs_api.retrieve(trace_id)
        else:
            run = c.read_run(trace_id)
        url = getattr(run, "url", None)
        if not url:
            import warnings
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)
                url = c.get_run_url(run=run, project_name=settings.langsmith_project)
    except Exception:  # noqa: BLE001
        return None
    if url:
        _URLS[trace_id] = url
    return url


# ------------------------------------------------------------------ feedback
def feedback(trace_id: str | None, key: str, *, score: float | None = None, value: Any = None,
             comment: str | None = None) -> bool:
    if not (enabled() and trace_id):
        return False
    kw = dict(key=key, score=score, value=redact(value), comment=redact(comment) if comment else None)
    try:
        try:   # trace_id lets LangSmith attach feedback that arrives before the trace has finished uploading
            client().create_feedback(run_id=trace_id, trace_id=trace_id, **kw)
        except TypeError:
            client().create_feedback(run_id=trace_id, **kw)
        return True
    except Exception:  # noqa: BLE001
        return False


def decision_feedback(db_run_id: str, decision: str, role: str, approver: str, reason: str | None,
                      tier: str) -> None:
    """Human decision -> feedback on the audit's root trace (the one stored in runs.trace_id)."""
    tid = run_trace_id(db_run_id)
    feedback(tid, "human_decision", score=1.0 if decision == "approved" else 0.0, value=decision,
             comment=f"{approver} ({role}): {reason or ''}")
    feedback(tid, "risk_tier", value=tier)


def outcome_feedback(db_run_id: str, risk: dict, findings: list[dict], decision: str | None) -> None:
    tid = run_trace_id(db_run_id)
    if not tid:
        return
    feedback(tid, "risk_score", score=round((risk.get("score") or 0) / 100, 2), value=risk.get("tier"))
    feedback(tid, "auto_cleared", score=1.0 if decision == "cleared" else 0.0)
    rejected = sum(1 for f in findings if f.get("verification") == "rejected")
    feedback(tid, "observer_rejected", score=float(rejected))
    if any(f.get("check_name") == "prompt_injection" for f in findings):
        feedback(tid, "prompt_injection_detected", score=1.0)


# ------------------------------------------------------------------ monitoring (read back from LangSmith)
def recent_traces(limit: int = 20) -> list[dict]:
    if not enabled():
        return []
    try:
        runs = client().list_runs(project_name=settings.langsmith_project, is_root=True, limit=limit)
        out = []
        for r in runs:
            lat = (r.end_time - r.start_time).total_seconds() if r.end_time and r.start_time else None
            out.append({"name": r.name, "status": r.status, "error": (r.error or "")[:120],
                        "latency_s": round(lat, 1) if lat else None, "tokens": r.total_tokens,
                        "start": r.start_time, "tags": ", ".join(t for t in (r.tags or []) if t.startswith("set:")),
                        "trace_id": str(r.id)})
        return out
    except Exception as e:  # noqa: BLE001
        return [{"name": "LangSmith unreachable", "error": f"{type(e).__name__}: {str(e)[:150]}"}]


def llm_usage(limit: int = 300) -> dict:
    """Token usage and latency of recent LLM calls, per model."""
    if not enabled():
        return {}
    try:
        stats: dict[str, dict] = {}
        for r in client().list_runs(project_name=settings.langsmith_project, run_type="llm", limit=limit):
            meta = (r.extra or {}).get("metadata", {}) if getattr(r, "extra", None) else {}
            model = meta.get("ls_model_name") or (r.extra or {}).get("invocation_params", {}).get("model") or "unknown"
            s = stats.setdefault(model, {"calls": 0, "errors": 0, "tokens": 0, "latency_s": 0.0})
            s["calls"] += 1
            s["errors"] += bool(r.error)
            s["tokens"] += r.total_tokens or 0
            if r.end_time and r.start_time:
                s["latency_s"] += (r.end_time - r.start_time).total_seconds()
        for s in stats.values():
            s["avg_latency_s"] = round(s.pop("latency_s") / s["calls"], 2) if s["calls"] else None
        return stats
    except Exception as e:  # noqa: BLE001
        return {"error": f"{type(e).__name__}: {str(e)[:150]}"}
