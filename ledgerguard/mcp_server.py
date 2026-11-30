"""LedgerGuard MCP server (Model Context Protocol, stdio transport).

    python -m scripts.mcp_server            # normally started BY the MCP client (ledgerguard/mcp_client.py)

Tools
  action tools (need an approval record; amounts/accounts/e-mails come from the database, never the caller)
    release_payment(run_id, approval_id)       simulated payment to the vendor's VERIFIED account
    hold_payment(run_id, approval_id)          simulated payment hold
    notify_vendor(run_id, approval_id, note)   e-mail DRAFT to the vendor's address on record
  read-only tools
    list_pending_approvals()  get_run(run_id)  vendor_profile(vendor_id)   (account numbers are masked)

Works with the MCP Python SDK 1.x (FastMCP) and 2.x (MCPServer). Any MCP client can connect, e.g. the MCP
Inspector:  npx @modelcontextprotocol/inspector python -m scripts.mcp_server
stdout is the protocol channel: nothing in here may print to stdout.
"""
from __future__ import annotations

try:                                   # mcp >= 2.0
    from mcp.server.mcpserver import MCPServer as _Server
except ImportError:                    # mcp 1.x
    from mcp.server.fastmcp import FastMCP as _Server

from . import actions
from . import observability as obs


def _traced(tool: str, fn, *args, **kw) -> dict:
    """Run one tool as span 'mcp_server:<tool>' INSIDE the calling audit's trace (the client passes its trace
    headers in LEDGERGUARD_TRACE_HEADERS), then upload at once: this subprocess is killed when the session ends."""
    try:
        with obs.scope(parent=obs.headers_from_env()):
            return obs.step(f"mcp_server:{tool}", "tool", tags=["mcp", "server"], outputs=lambda r: r)(fn)(*args, **kw)
    finally:
        obs.flush()

INSTRUCTIONS = ("LedgerGuard accounts-payable actions. Payment and notification tools only work with an approval "
                "record created by the LedgerGuard supervisor or a human reviewer; anything else is refused and "
                "logged. All actions are simulated.")

server = _Server("ledgerguard-actions", instructions=INSTRUCTIONS)


@server.tool()
def release_payment(run_id: str, approval_id: str) -> dict:
    """Release payment for an audited invoice. Needs an 'approved' approval for this run with a role that matches
    the risk tier. Pays the approved amount to the vendor's verified account on record (simulated)."""
    return _traced("release_payment", actions.release_payment, run_id, approval_id, caller="mcp")


@server.tool()
def hold_payment(run_id: str, approval_id: str) -> dict:
    """Put an invoice's payment on hold. Needs a 'rejected' approval for this run (simulated)."""
    return _traced("hold_payment", actions.hold_payment, run_id, approval_id, caller="mcp")


@server.tool()
def notify_vendor(run_id: str, approval_id: str, note: str = "") -> dict:
    """Draft an e-mail to the vendor's address on record about the decision (simulated, not sent)."""
    return _traced("notify_vendor", actions.notify_vendor, run_id, approval_id, note, caller="mcp")


@server.tool()
def list_pending_approvals() -> dict:
    """Audits paused and waiting for a human decision."""
    return {"pending": _traced("list_pending_approvals", actions.pending_approvals)}   # a dict, not a list: SDK 1.x splits lists into many blocks


@server.tool()
def get_run(run_id: str) -> dict:
    """Status, risk tier, findings, approvals and executed/refused actions of one audit run."""
    return _traced("get_run", actions.run_summary, run_id)


@server.tool()
def vendor_profile(vendor_id: str) -> dict:
    """Vendor record, bank-account history (masked) and dispute history."""
    return _traced("vendor_profile", actions.vendor_profile, vendor_id)


def main() -> None:
    server.run("stdio")


if __name__ == "__main__":
    main()
