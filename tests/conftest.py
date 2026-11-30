"""Test settings. Loaded by pytest before any test module imports ledgerguard.

Unit tests are offline: turn LangSmith tracing off, otherwise every @traceable agent call queues a trace
and pytest hangs at exit while the LangSmith client uploads them. (load_dotenv never overrides variables
that are already set, so this wins over LANGSMITH_TRACING=true in .env.)
"""
import os

os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"

# tests must never change the real agent settings in Supabase: use the local JSON file store
os.environ["AGENT_CONFIG_STORE"] = "file"
os.environ["MCP_TRANSPORT"] = "inprocess"
