"""Run the A2A server: every LedgerGuard agent becomes an A2A agent.

    python -m scripts.a2a_server                       # http://127.0.0.1:8765, live agents, Postgres checkpoints
    python -m scripts.a2a_server --offline             # gold inputs, no DB writes, in-memory checkpoints

Then: python -m scripts.a2a_demo   (or point any A2A client at http://127.0.0.1:8765/.well-known/agent-card.json)
Set A2A_TOKEN in .env to require "Authorization: Bearer <token>" on every JSON-RPC call.
"""
from __future__ import annotations

import argparse

import uvicorn

from ledgerguard.a2a.server import create_app


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--offline", action="store_true")
    a = ap.parse_args()
    defaults = dict(source="gold", save=False, memory="json") if a.offline else {}
    app = create_app(base_url=f"http://{a.host}:{a.port}", checkpoint="memory" if a.offline else "postgres",
                     defaults=defaults)
    print(f"A2A server on http://{a.host}:{a.port}  (agent directory: /agents, root card: /.well-known/agent-card.json)")
    uvicorn.run(app, host=a.host, port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
