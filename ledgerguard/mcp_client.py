"""MCP client used by the Supervisor's `act` step (via the registry's `action_server` service).

MCP_TRANSPORT=stdio (default): starts `python -m scripts.mcp_server` as a subprocess and talks MCP over stdio,
                               one session per audit (all of its tool calls).
MCP_TRANSPORT=inprocess      : calls the same tool functions directly (fast; for bulk evaluation runs).
Results are always dicts like {"status": "executed" | "refused" | "error", "action": ..., ...}.
"""
from __future__ import annotations

import asyncio
import contextvars
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from . import observability as obs
from .config import ROOT, settings


def _parse(tool: str, result: Any) -> dict:
    text = "".join(getattr(c, "text", "") for c in (getattr(result, "content", None) or []))
    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else {"status": "ok", "action": tool, "result": data}
    except ValueError:
        return {"status": "error", "action": tool, "reason": text[:300] or "empty MCP response"}


def _params():
    from mcp import StdioServerParameters
    env = {**os.environ}
    h = obs.headers()            # the current audit's trace -> the server's spans nest inside it
    if h:
        env[obs.TRACE_HEADERS_ENV] = json.dumps(h)
    return StdioServerParameters(command=sys.executable, args=["-m", "scripts.mcp_server"], cwd=str(ROOT), env=env)


def _span(tool: str, transport: str):
    return obs.step(f"mcp:{tool}", "tool", tags=["mcp", "client", f"transport:{transport}"],
                    inputs=lambda i: {"tool": tool, "arguments": i.get("args"), "transport": transport},
                    outputs=lambda r: r)


async def _call_one(s: Any, tool: str, args: dict) -> dict:
    return _parse(tool, await s.call_tool(tool, args))


async def _session(calls: list[tuple[str, dict]], list_only: bool = False) -> Any:
    from mcp import ClientSession
    from mcp.client.stdio import stdio_client
    async with stdio_client(_params()) as streams:
        read, write = streams[0], streams[1]
        async with ClientSession(read, write) as s:
            await s.initialize()
            if list_only:
                return [t.name for t in (await s.list_tools()).tools]
            return [await _span(tool, "stdio")(_call_one)(s, tool, args) for tool, args in calls]


def _run(coro) -> Any:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with ThreadPoolExecutor(max_workers=1) as ex:      # already inside an event loop (e.g. the A2A server)
        # copy the context so the worker thread stays inside the current trace
        return ex.submit(contextvars.copy_context().run, asyncio.run, coro).result()


def call_tools(calls: list[tuple[str, dict]], transport: str | None = None) -> list[dict]:
    transport = transport or settings.mcp_transport
    if transport == "inprocess":
        from . import actions
        return [_span(tool, "inprocess")(lambda args, t=tool: actions.TOOLS[t](**args, caller="supervisor-inprocess"))(args)
                for tool, args in calls]
    return _run(_session(calls))


def list_tools() -> list[str]:
    return _run(_session([], list_only=True))
