"""LLM usage and cost per audit (proposal Objective 8: "cost per invoice", "latency").

    with measure() as m:            # around one audit / resume (graph entry points, evaluation)
        ...
    m.calls, m.tokens_in, m.tokens_out, m.cost_usd, m.ms, m.by_model

Token counts come from a LangChain callback registered as a configure hook: it sees every chat-model call made in
this context (LangGraph nodes and structured-output calls included). Prices: settings.groq_prices (USD per million tokens).
"""
from __future__ import annotations

import contextlib
import time
from dataclasses import dataclass, field
from typing import Iterator

from .config import settings


def prices() -> dict[str, tuple[float, float]]:
    out = {}
    for part in settings.groq_prices.split(";"):
        if "=" in part and "/" in part:
            model, pr = part.split("=", 1)
            pin, pout = pr.split("/", 1)
            try:
                out[model.strip()] = (float(pin), float(pout))
            except ValueError:
                continue
    return out


def cost(model: str, tokens_in: int, tokens_out: int) -> float:
    p = prices()
    pin, pout = p.get(model) or p.get(model.split("/")[-1]) or next(
        (v for k, v in p.items() if k.split("/")[-1] in model), (0.0, 0.0))
    return round((tokens_in * pin + tokens_out * pout) / 1_000_000, 6)


@dataclass
class Usage:
    ms: int = 0
    by_model: dict[str, dict[str, int]] = field(default_factory=dict)

    @property
    def calls(self) -> int:
        return sum(v.get("calls", 0) for v in self.by_model.values())

    @property
    def tokens_in(self) -> int:
        return sum(v.get("input_tokens", 0) for v in self.by_model.values())

    @property
    def tokens_out(self) -> int:
        return sum(v.get("output_tokens", 0) for v in self.by_model.values())

    @property
    def cost_usd(self) -> float:
        return round(sum(cost(m, v.get("input_tokens", 0), v.get("output_tokens", 0))
                         for m, v in self.by_model.items()), 6)

    def as_dict(self) -> dict:
        return {"ms": self.ms, "llm_calls": self.calls, "tokens_in": self.tokens_in, "tokens_out": self.tokens_out,
                "cost_usd": self.cost_usd, "by_model": self.by_model}


_VAR = None
_HANDLER_CLS = None


def _setup():
    """Register a LangChain callback that every chat-model call in a measure() block reports to (once)."""
    global _VAR, _HANDLER_CLS
    if _HANDLER_CLS is not None:
        return True
    try:
        from contextvars import ContextVar

        from langchain_core.callbacks import BaseCallbackHandler
        from langchain_core.tracers.context import register_configure_hook
    except Exception:  # noqa: BLE001
        return False

    class _Counter(BaseCallbackHandler):
        def __init__(self) -> None:
            super().__init__()
            self.by_model: dict[str, dict[str, int]] = {}

        def on_llm_end(self, response, **kwargs) -> None:  # noqa: ANN001
            for gens in getattr(response, "generations", []) or []:
                for g in gens:
                    msg = getattr(g, "message", None)
                    um = getattr(msg, "usage_metadata", None) or {}
                    meta = getattr(msg, "response_metadata", None) or {}
                    model = meta.get("model_name") or meta.get("model") or "unknown"
                    row = self.by_model.setdefault(model, {"calls": 0, "input_tokens": 0, "output_tokens": 0})
                    row["calls"] += 1
                    row["input_tokens"] += int(um.get("input_tokens", 0) or 0)
                    row["output_tokens"] += int(um.get("output_tokens", 0) or 0)

    _VAR = ContextVar("ledgerguard_usage_counter", default=None)
    register_configure_hook(_VAR, inheritable=True)
    _HANDLER_CLS = _Counter
    return True


@contextlib.contextmanager
def measure() -> Iterator[Usage]:
    u = Usage()
    t0 = time.perf_counter()
    cb = token = None
    if _setup():
        cb = _HANDLER_CLS()
        token = _VAR.set(cb)
    try:
        yield u
    finally:
        u.ms = int((time.perf_counter() - t0) * 1000)
        if token is not None:
            _VAR.reset(token)
            u.by_model = cb.by_model


def record_run(run_id: str, u: Usage) -> None:
    """Add this phase's machine time and LLM usage to the run (an audit + its resumes add up)."""
    try:
        from .db import execute
        execute("update runs set latency_ms = coalesce(latency_ms, 0) + %s, llm_calls = llm_calls + %s, "
                "tokens_in = tokens_in + %s, tokens_out = tokens_out + %s, cost_usd = cost_usd + %s "
                "where run_id = %s", (u.ms, u.calls, u.tokens_in, u.tokens_out, u.cost_usd, run_id))
    except Exception:  # noqa: BLE001   accounting must never break an audit (e.g. migration 005 not applied yet)
        pass
