"""A2A server: exposes every agent in the registry as an A2A agent (Starlette app, run with uvicorn).

    python -m scripts.a2a_server                    # http://127.0.0.1:8765

Routes
  GET  /.well-known/agent-card.json              supervisor's card (the entry-point agent)
  GET  /agents                                   directory: all cards + enabled flag + live metrics
  GET  /agents/<name>/.well-known/agent-card.json
  POST /agents/<name>                            JSON-RPC 2.0: message/send | tasks/get | tasks/cancel

Specialists run synchronously: message/send returns a completed (or failed/rejected) Task whose artifact is
the agent's JSON result. The supervisor returns `input-required` when the audit pauses for human approval;
the client answers by sending a message with the same taskId and a DataPart {decision, approver, role, reason}.
Supervisor task id == runs.run_id == LangGraph thread_id, so a paused audit survives a server restart
(checkpoints are in Postgres).
"""
from __future__ import annotations

import threading
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from ..config import settings
from ..registry import AgentDisabled, AgentRegistry, registry as default_registry
from . import protocol as p


class A2AServer:
    def __init__(self, base_url: str | None = None, reg: AgentRegistry | None = None,
                 checkpoint: str = "postgres", token: str | None = None, defaults: dict | None = None):
        self.base_url = base_url or settings.a2a_url
        self.reg = reg or default_registry
        self.checkpoint = checkpoint
        self.token = settings.a2a_token if token is None else token
        self.defaults = defaults or {}          # default supervisor options (e.g. source=gold in tests)
        self.tasks: dict[str, dict] = {}
        self.task_agent: dict[str, str] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------- HTTP
    def app(self) -> Starlette:
        async def root_card(request: Request) -> JSONResponse:
            return await self._card(request, "supervisor")

        async def named_card(request: Request) -> JSONResponse:
            return await self._card(request, request.path_params["name"])

        return Starlette(routes=[
            Route("/.well-known/agent-card.json", root_card),
            Route("/.well-known/agent.json", root_card),
            Route("/agents", self._directory),
            Route("/agents/{name}/.well-known/agent-card.json", named_card),
            Route("/agents/{name}", self._rpc, methods=["POST"]),
        ])

    async def _card(self, request: Request, name: str) -> JSONResponse:
        try:
            spec = self.reg.get(name)
        except KeyError:
            return JSONResponse({"error": f"unknown agent {name}"}, status_code=404)
        return JSONResponse(p.agent_card(spec, self.base_url, secured=bool(self.token)))

    async def _directory(self, request: Request) -> JSONResponse:
        return JSONResponse({"agents": [
            {"card": p.agent_card(s, self.base_url, bool(self.token)), "enabled": self.reg.is_enabled(s.name),
             "metrics": self.reg.metrics[s.name]} for s in self.reg.list()]})

    async def _rpc(self, request: Request) -> JSONResponse:
        name = request.path_params["name"]
        if self.token and request.headers.get("authorization") != f"Bearer {self.token}":
            return JSONResponse(p.rpc_error(None, p.INVALID_REQUEST, "unauthorized: bearer token required"),
                                status_code=401)
        try:
            req = await request.json()
        except Exception:  # noqa: BLE001
            return JSONResponse(p.rpc_error(None, p.PARSE_ERROR, "invalid JSON"))
        rid = req.get("id") if isinstance(req, dict) else None
        if not isinstance(req, dict) or req.get("jsonrpc") != "2.0" or "method" not in req:
            return JSONResponse(p.rpc_error(rid, p.INVALID_REQUEST, "not a JSON-RPC 2.0 request"))
        try:
            self.reg.get(name)
        except KeyError:
            return JSONResponse(p.rpc_error(rid, p.METHOD_NOT_FOUND, f"unknown agent {name}"))
        handler = {"message/send": self._send, "tasks/get": self._get, "tasks/cancel": self._cancel}.get(req["method"])
        if handler is None:
            code = p.UNSUPPORTED_OPERATION if req["method"] in ("message/stream", "tasks/resubscribe") \
                else p.METHOD_NOT_FOUND
            return JSONResponse(p.rpc_error(rid, code, f"method {req['method']} not supported"))
        # agents are blocking (LLM / DB calls): run them in a worker thread, inside the caller's trace
        # (the A2A client sends its LangSmith trace headers: langsmith-trace + baggage)
        from starlette.concurrency import run_in_threadpool
        parent = {k: request.headers[k] for k in ("langsmith-trace", "baggage") if k in request.headers} or None
        return JSONResponse(await run_in_threadpool(self._in_trace, parent, handler, name, rid,
                                                    req.get("params") or {}))

    @staticmethod
    def _in_trace(parent: dict | None, handler, *args) -> dict:
        from ..observability import scope
        with scope(parent=parent):
            return handler(*args)

    # ------------------------------------------------------------- JSON-RPC methods
    def _get(self, name: str, rid: Any, params: dict) -> dict:
        task = self.tasks.get(params.get("id", ""))
        if task is None or self.task_agent.get(task["id"]) != name:
            return p.rpc_error(rid, p.TASK_NOT_FOUND, "task not found")
        return p.rpc_result(rid, task)

    def _cancel(self, name: str, rid: Any, params: dict) -> dict:
        task = self.tasks.get(params.get("id", ""))
        if task is None or self.task_agent.get(task["id"]) != name:
            return p.rpc_error(rid, p.TASK_NOT_FOUND, "task not found")
        if task["status"]["state"] in p.TERMINAL:
            return p.rpc_error(rid, p.TASK_NOT_CANCELABLE, f"task is {task['status']['state']}")
        return p.rpc_result(rid, p.set_state(task, "canceled"))

    def _send(self, name: str, rid: Any, params: dict) -> dict:
        msg = params.get("message")
        if not isinstance(msg, dict) or not isinstance(msg.get("parts"), list):
            return p.rpc_error(rid, p.INVALID_PARAMS, "params.message with parts is required")
        payload = p.first_data(msg["parts"])
        if name == "supervisor":
            return self._send_supervisor(rid, msg, payload)
        task = p.new_task(context_id=msg.get("contextId"))
        task["history"].append(msg)
        self._store(task, name)
        p.set_state(task, "working")
        try:
            result = self.reg.invoke(name, payload, transport="local")
            p.add_artifact(task, f"{name}-result", result)
            p.set_state(task, "completed")
        except AgentDisabled as e:
            p.set_state(task, "rejected", p.message("agent", [p.text_part(str(e))], task["id"], task["contextId"]))
        except Exception as e:  # noqa: BLE001
            p.set_state(task, "failed", p.message("agent", [p.text_part(f"{type(e).__name__}: {e}")],
                                                  task["id"], task["contextId"]))
        return p.rpc_result(rid, task)

    def _send_supervisor(self, rid: Any, msg: dict, payload: dict) -> dict:
        from ..graph import audit_set, checkpointer, resume_audit
        task_id = msg.get("taskId")
        try:
            with checkpointer(self.checkpoint) as saver:
                if task_id:                                   # answer to an input-required task
                    task = self.tasks.get(task_id) or p.new_task(task_id)
                    if task["status"]["state"] in p.TERMINAL:
                        return p.rpc_error(rid, p.INVALID_PARAMS, f"task {task_id} is already {task['status']['state']}")
                    out = resume_audit(task_id, payload, saver=saver)
                else:
                    if not payload.get("set_id"):
                        return p.rpc_error(rid, p.INVALID_PARAMS, "DataPart {\"set_id\": ...} is required")
                    opts = {**self.defaults, **{k: v for k, v in payload.items() if k != "set_id"}}
                    out = audit_set(payload["set_id"], saver=saver, **opts)
                    task = p.new_task(out["thread_id"])        # task id == run id == thread id
        except AgentDisabled as e:
            t = p.new_task()
            return p.rpc_result(rid, p.set_state(t, "rejected", p.message("agent", [p.text_part(str(e))], t["id"])))
        except ValueError as e:
            return p.rpc_error(rid, p.INVALID_PARAMS, str(e))
        task["history"].append(msg)
        self._store(task, "supervisor")
        if out["status"] == "paused":
            req = out["approval_request"]
            text = (f"Human approval needed: {req['set_id']} is tier {req['tier']} (score {req['score']}), "
                    f"sign-off role {req['required_role']}. Reply on this task with a DataPart "
                    "{decision, approver, role, reason}.")
            if req.get("previous_answer_refused"):
                text = f"Previous answer refused: {req['previous_answer_refused']}. " + text
            p.set_state(task, "input-required", p.message("agent", [p.text_part(text), p.data_part(req)],
                                                         task["id"], task["contextId"]))
        elif out["status"] == "done":
            p.add_artifact(task, "audit-result", {k: out[k] for k in ("set_id", "decision", "risk", "approval",
                                                                       "steps", "skipped", "observer", "findings")})
            p.set_state(task, "completed")
        else:
            p.set_state(task, "failed", p.message("agent", [p.text_part(out.get("error") or "audit failed")],
                                                  task["id"], task["contextId"]))
        return p.rpc_result(rid, task)

    def _store(self, task: dict, name: str) -> None:
        with self._lock:
            self.tasks[task["id"]] = task
            self.task_agent[task["id"]] = name


def create_app(**kw) -> Starlette:
    return A2AServer(**kw).app()
