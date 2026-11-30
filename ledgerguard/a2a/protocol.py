"""A2A data shapes (JSON-RPC 2.0 binding): Agent Card, Message, Part, Task, errors."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

PROTOCOL_VERSION = "0.3.0"
TERMINAL = {"completed", "failed", "canceled", "rejected"}

# JSON-RPC + A2A error codes
PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS, INTERNAL_ERROR = -32700, -32600, -32601, -32602, -32603
TASK_NOT_FOUND, TASK_NOT_CANCELABLE, UNSUPPORTED_OPERATION = -32001, -32002, -32004


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def text_part(text: str) -> dict:
    return {"kind": "text", "text": text}


def data_part(data: dict) -> dict:
    return {"kind": "data", "data": data}


def message(role: str, parts: list[dict], task_id: str | None = None, context_id: str | None = None) -> dict:
    m = {"kind": "message", "role": role, "parts": parts, "messageId": str(uuid.uuid4())}
    if task_id:
        m["taskId"] = task_id
    if context_id:
        m["contextId"] = context_id
    return m


def new_task(task_id: str | None = None, context_id: str | None = None) -> dict:
    tid = task_id or str(uuid.uuid4())
    return {"kind": "task", "id": tid, "contextId": context_id or tid,
            "status": {"state": "submitted", "timestamp": now()}, "artifacts": [], "history": []}


def set_state(task: dict, state: str, msg: dict | None = None) -> dict:
    task["status"] = {"state": state, "timestamp": now(), **({"message": msg} if msg else {})}
    return task


def add_artifact(task: dict, name: str, data: dict) -> dict:
    task["artifacts"].append({"artifactId": str(uuid.uuid4()), "name": name, "parts": [data_part(data)]})
    return task


def first_data(parts: list[dict]) -> dict:
    """The payload of a message: its first DataPart (or {"text": ...} if it only has text)."""
    for p in parts:
        if p.get("kind") == "data" and isinstance(p.get("data"), dict):
            return p["data"]
    texts = [p.get("text", "") for p in parts if p.get("kind") == "text"]
    return {"text": "\n".join(texts)} if texts else {}


def rpc_result(req_id: Any, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def rpc_error(req_id: Any, code: int, msg: str, data: Any = None) -> dict:
    err = {"code": code, "message": msg}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": err}


def agent_card(spec, base_url: str, secured: bool = False) -> dict:
    """A2A Agent Card for a registry AgentSpec."""
    card = {
        "protocolVersion": PROTOCOL_VERSION,
        "name": spec.title,
        "description": spec.description,
        "url": f"{base_url.rstrip('/')}/agents/{spec.name}",
        "preferredTransport": "JSONRPC",
        "version": spec.version,
        "provider": {"organization": "LedgerGuard (FAST NUCES)", "url": base_url},
        "capabilities": {"streaming": False, "pushNotifications": False, "stateTransitionHistory": True},
        "defaultInputModes": ["application/json", "text/plain"],
        "defaultOutputModes": ["application/json"],
        "skills": [{"id": s.id, "name": s.name, "description": s.description, "tags": s.tags,
                    "examples": s.examples, "inputModes": ["application/json"], "outputModes": ["application/json"]}
                   for s in spec.skills],
        "metadata": {"registry_name": spec.name, "kind": spec.kind, "model": spec.model, "tools": spec.tools,
                     "is_agent": spec.is_agent},
    }
    if secured:
        card["securitySchemes"] = {"bearer": {"type": "http", "scheme": "bearer"}}
        card["security"] = [{"bearer": []}]
    return card
