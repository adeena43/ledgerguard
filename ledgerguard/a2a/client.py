"""A2A client: discover agents (Agent Cards) and send them tasks over JSON-RPC 2.0.

Used by the registry when AGENT_TRANSPORT=a2a (the supervisor then talks to every specialist over A2A),
and by scripts.a2a_demo.
"""
from __future__ import annotations

import uuid
from typing import Any

import httpx

from ..config import settings
from . import protocol as p


class A2AError(RuntimeError):
    pass


class A2AClient:
    def __init__(self, base_url: str | None = None, token: str | None = None, http: httpx.Client | None = None,
                 timeout: float = 600.0):
        self.base_url = (base_url or settings.a2a_url).rstrip("/")
        token = settings.a2a_token if token is None else token
        self.headers = {"Authorization": f"Bearer {token}"} if token else {}
        self.http = http or httpx.Client(timeout=timeout)

    # ---- discovery
    def directory(self) -> list[dict]:
        return self.http.get(f"{self.base_url}/agents").json()["agents"]

    def card(self, agent: str | None = None) -> dict:
        path = f"/agents/{agent}/.well-known/agent-card.json" if agent else "/.well-known/agent-card.json"
        r = self.http.get(self.base_url + path)
        r.raise_for_status()
        return r.json()

    # ---- JSON-RPC
    def rpc(self, agent: str, method: str, params: dict) -> dict:
        from ..observability import headers as trace_headers
        r = self.http.post(f"{self.base_url}/agents/{agent}", headers={**self.headers, **(trace_headers() or {})},
                           json={"jsonrpc": "2.0", "id": str(uuid.uuid4()), "method": method, "params": params})
        body = r.json()
        if "error" in body:
            e = body["error"]
            raise A2AError(f"A2A error {e['code']}: {e['message']}")
        return body["result"]

    def send(self, agent: str, data: dict, task_id: str | None = None, text: str | None = None) -> dict:
        parts = ([p.text_part(text)] if text else []) + [p.data_part(data)]
        return self.rpc(agent, "message/send", {"message": p.message("user", parts, task_id=task_id)})

    def get_task(self, agent: str, task_id: str) -> dict:
        return self.rpc(agent, "tasks/get", {"id": task_id})

    def cancel(self, agent: str, task_id: str) -> dict:
        return self.rpc(agent, "tasks/cancel", {"id": task_id})

    # ---- convenience for the registry
    def call(self, agent: str, payload: dict) -> dict[str, Any]:
        """Send a task to a specialist and return its JSON result (raises if the task did not complete)."""
        task = self.send(agent, payload)
        state = task["status"]["state"]
        if state != "completed":
            msg = task["status"].get("message", {})
            text = " ".join(x.get("text", "") for x in msg.get("parts", []) if x.get("kind") == "text")
            raise A2AError(f"{agent} task {state}: {text}")
        return task["artifacts"][0]["parts"][0]["data"]
