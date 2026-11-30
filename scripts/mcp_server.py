"""Start the LedgerGuard MCP server on stdio (MCP clients start this themselves).

    python -m scripts.mcp_server
    npx @modelcontextprotocol/inspector python -m scripts.mcp_server     # optional: browse the tools in a UI
"""
from ledgerguard.mcp_server import main

if __name__ == "__main__":
    main()
