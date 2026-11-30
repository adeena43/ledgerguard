"""Live progress messages from inside long agent steps (Groq waits, retries, cache top-ups).

Agents call say("[groq] per-minute limit, waiting 20s ..."): it is printed for the terminal as before AND passed to
whoever is listening in this context - the Streamlit UI shows it in the audit's live progress panel, so a long wait
reads as "waiting for Groq", not as a frozen app. LangGraph runs nodes with a copy of the caller's context, so a
listener set around the audit sees messages from every node.
"""
from __future__ import annotations

import contextlib
import contextvars
from typing import Callable, Iterator

_LISTENER: contextvars.ContextVar[Callable[[str], None] | None] = contextvars.ContextVar("lg_progress", default=None)


def say(msg: str) -> None:
    print(msg)
    fn = _LISTENER.get()
    if fn is not None:
        try:
            fn(msg.strip())
        except Exception:  # noqa: BLE001   a UI problem must never break an agent
            pass


@contextlib.contextmanager
def listening(fn: Callable[[str], None]) -> Iterator[None]:
    token = _LISTENER.set(fn)
    try:
        yield
    finally:
        _LISTENER.reset(token)
