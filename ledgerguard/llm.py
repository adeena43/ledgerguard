"""The ONLY module that talks to the LLM provider (proposal section 11: provider calls stay in one module).

Groq free tier has per-model limits:
  * per-minute (TPM/RPM) -> we wait the time Groq asks for and retry
  * per-day (TPD/RPD)    -> we switch to the next model in the fallback chain for the rest of the run
gpt-oss models run with reasoning_effort=low (fewer hidden reasoning tokens = less quota, faster).
LangSmith tracing is automatic (LANGSMITH_TRACING / LANGSMITH_API_KEY in .env).
"""
from __future__ import annotations

import contextvars
import re
import time
from contextlib import contextmanager
from functools import lru_cache
from typing import Any, Callable, Type, TypeVar

from langchain_groq import ChatGroq
from pydantic import BaseModel

from .progress import say
from .config import require, settings
from .observability import mark, step

T = TypeVar("T", bound=BaseModel)
_EXHAUSTED: set[str] = set()   # models that hit their daily limit in this process
MAX_WAITS = 10
# per-agent model override, set by the agent management layer (registry.invoke) around one agent call
_OVERRIDE: contextvars.ContextVar[str | None] = contextvars.ContextVar("ledgerguard_model_override", default=None)


@contextmanager
def model_override(model: str | None):
    """Inside this block every LLM call uses `model` (when given) instead of GROQ_MODEL / GROQ_FAST_MODEL."""
    token = _OVERRIDE.set(model) if model else None
    try:
        yield
    finally:
        if token is not None:
            _OVERRIDE.reset(token)


def _chain(fast: bool) -> list[str]:
    first = _OVERRIDE.get() or (settings.groq_fast_model if fast else settings.groq_model)
    if settings.strict_model:  # evaluation mode: same model for every call, stop at the daily limit
        return [first]
    chain = [first, settings.groq_fast_model, settings.groq_model, settings.groq_fallback_model]
    return list(dict.fromkeys(m for m in chain if m))


def model_name(fast: bool = False) -> str:
    for m in _chain(fast):
        if m not in _EXHAUSTED:
            return m
    raise RuntimeError("All Groq models hit their DAILY limit: " + ", ".join(sorted(_EXHAUSTED)) +
                       ". Wait for the reset or add another model as GROQ_FALLBACK_MODEL in .env. "
                       "Cached results are kept, so re-running later continues where it stopped.")


@lru_cache(maxsize=8)
def _llm(model: str, temperature: float) -> ChatGroq:
    require("groq_api_key")
    kw: dict[str, Any] = {}
    if model.startswith("openai/gpt-oss") and settings.reasoning_effort:
        kw["reasoning_effort"] = settings.reasoning_effort
    return ChatGroq(model=model, api_key=settings.groq_api_key, temperature=temperature,
                    max_retries=0, timeout=120, **kw)   # timeout: never wait forever on a stalled request


def get_llm(fast: bool = False, temperature: float = 0.0) -> ChatGroq:
    return _llm(model_name(fast), temperature)


def structured_llm(schema: Type[T], fast: bool = False, method: str = "json_schema"):
    """LLM whose output is parsed and validated into `schema` (a Pydantic model)."""
    return get_llm(fast=fast).with_structured_output(schema, method=method)


# ------------------------------------------------------------------ rate-limit handling
def _is_rate_limit(e: BaseException) -> bool:
    return "RateLimit" in type(e).__name__ or "429" in str(e) or "rate limit" in str(e).lower()


def _is_daily(e: BaseException) -> bool:
    s = str(e)
    return "per day" in s.lower() or "TPD" in s or "RPD" in s


def _wait_seconds(e: BaseException, attempt: int) -> float:
    m = re.search(r"try again in (?:(\d+)h)?(?:(\d+)m)?([\d.]+)s", str(e))
    if m:
        h, mnt, sec = (float(x) if x else 0.0 for x in m.groups())
        return min(h * 3600 + mnt * 60 + sec + 1.0, 90.0)
    return min(5 * 2 ** attempt, 60)


@step("groq_rate_limit_wait", "chain", outputs=lambda _: {"waited": True})
def _wait(seconds: float, reason: str) -> None:
    """A visible span in the trace while we sleep on a Groq per-minute limit."""
    time.sleep(seconds)


def invoke(build: Callable[[], Any], messages: Any, **kwargs: Any) -> Any:
    """Call `build()` (returns a runnable) and invoke it. `build` is re-run after a model switch."""
    for attempt in range(MAX_WAITS):
        runnable = build()
        try:
            return runnable.invoke(messages, **kwargs)
        except Exception as e:  # noqa: BLE001
            if not _is_rate_limit(e):
                raise
            if _is_daily(e):
                m = re.search(r"model `([^`]+)`", str(e))
                dead = m.group(1) if m else settings.groq_model
                _EXHAUSTED.add(dead)
                say(f"  [groq] DAILY limit reached for {dead} -> switching to {model_name()}")
                mark("groq_model_switch", exhausted=dead, now_using=model_name(), reason=str(e)[:300])
                continue
            wait = _wait_seconds(e, attempt)
            say(f"  [groq] per-minute limit, waiting {wait:.0f}s ...")
            _wait(wait, str(e)[:300])
    raise RuntimeError("Groq rate limit: gave up after repeated waits.")


def invoke_structured(schema: Type[T], messages: Any, fast: bool = False, config: dict | None = None) -> T:
    """Structured call; falls back from json_schema to function calling if the model rejects the schema."""
    try:
        return invoke(lambda: structured_llm(schema, fast), messages, config=config)
    except Exception as e:  # noqa: BLE001
        if _is_rate_limit(e) or isinstance(e, RuntimeError):
            raise
        return invoke(lambda: structured_llm(schema, fast, method="function_calling"), messages, config=config)
