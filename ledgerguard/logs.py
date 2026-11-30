"""Local structured logging: one JSON object per line in data/logs/ledgerguard.jsonl (rotating, 5 x 2 MB).

Every audit_log event and every agent call is mirrored here, so there is a local record even when the database
or LangSmith is unreachable. Nothing is written to stdout (the MCP server uses stdout for the protocol).
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from typing import Any

from .config import settings

_LOGGER: logging.Logger | None = None


class _Json(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        base = {"ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), "level": record.levelname,
                "event": record.getMessage()}
        base.update(getattr(record, "fields", {}))
        return json.dumps(base, default=str)


def get_logger() -> logging.Logger:
    global _LOGGER
    if _LOGGER is None:
        _LOGGER = logging.getLogger("ledgerguard")
        _LOGGER.setLevel(logging.INFO)
        _LOGGER.propagate = False
        try:
            d = settings.data_dir / "logs"
            d.mkdir(parents=True, exist_ok=True)
            h = RotatingFileHandler(d / "ledgerguard.jsonl", maxBytes=2_000_000, backupCount=5, encoding="utf-8")
            h.setFormatter(_Json())
            _LOGGER.addHandler(h)
        except OSError:
            _LOGGER.addHandler(logging.NullHandler())
    return _LOGGER


def log(event: str, level: int = logging.INFO, **fields: Any) -> None:
    try:
        from .observability import redact
        get_logger().log(level, event, extra={"fields": redact(fields)})
    except Exception:  # noqa: BLE001  logging must never break an audit
        pass
