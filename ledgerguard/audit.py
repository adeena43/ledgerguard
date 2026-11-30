"""Append-only audit log. Every agent step, finding, decision and simulated action is recorded here."""
from __future__ import annotations

import json
from typing import Any

from .db import execute


def log_event(
    actor: str,
    event: str,
    payload: dict[str, Any] | None = None,
    run_id: str | None = None,
    set_id: str | None = None,
) -> None:
    from .logs import log
    log(event, actor=actor, run_id=run_id, set_id=set_id, payload=payload or {})   # local JSON-lines mirror
    execute(
        "insert into audit_log (run_id, set_id, actor, event, payload) values (%s, %s, %s, %s, %s::jsonb)",
        (run_id, set_id, actor, event, json.dumps(payload or {}, default=str)),
    )
