"""Central settings. Every module reads config from here, never from os.environ directly."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")
# LangSmith/LangChain read their settings from os.environ, not from this module: make sure the project name the UI
# reads traces from is the one traces are written to (without it, traces land in LangSmith's "default" project).
os.environ.setdefault("LANGSMITH_PROJECT", os.getenv("LANGCHAIN_PROJECT", "ledgerguard"))


def _get(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


@dataclass(frozen=True)
class Settings:
    # LLM
    groq_api_key: str = _get("GROQ_API_KEY")
    groq_model: str = _get("GROQ_MODEL", "openai/gpt-oss-120b")
    groq_fast_model: str = _get("GROQ_FAST_MODEL", "openai/gpt-oss-20b")
    groq_fallback_model: str = _get("GROQ_FALLBACK_MODEL", "")   # optional 3rd model, e.g. qwen/qwen3.6-27b
    reasoning_effort: str = _get("LLM_REASONING_EFFORT", "low")  # gpt-oss: low | medium | high
    # true = never fall back to another model when the daily limit is hit (stop instead).
    # Use for evaluation runs so every result comes from the same model.
    strict_model: bool = _get("LLM_STRICT_MODEL", "false").lower() == "true"
    # Embeddings
    jina_api_key: str = _get("JINA_API_KEY")
    jina_model: str = _get("JINA_MODEL", "jina-embeddings-v3")
    embed_dim: int = int(_get("EMBED_DIM", "1024"))
    # Database
    db_url: str = _get("SUPABASE_DB_URL")
    # Unstructured
    unstructured_api_key: str = _get("UNSTRUCTURED_API_KEY")
    unstructured_api_url: str = _get(
        "UNSTRUCTURED_API_URL", "https://api.unstructuredapp.io/general/v0/general"
    )
    # LangSmith
    langsmith_api_key: str = _get("LANGSMITH_API_KEY")
    langsmith_project: str = _get("LANGSMITH_PROJECT", "ledgerguard")
    # LANGSMITH_TRACING=true turns tracing on (LANGCHAIN_TRACING_V2 is the legacy name of the same switch)
    langsmith_tracing: bool = (_get("LANGSMITH_TRACING") or _get("LANGCHAIN_TRACING_V2", "false")).lower() == "true"
    langsmith_endpoint: str = _get("LANGSMITH_ENDPOINT", "https://api.smith.langchain.com")
    langsmith_hide_raw: bool = _get("LANGSMITH_MASK_ACCOUNTS", "true").lower() == "true"  # mask IBANs in LLM traces

    # Agent management + A2A
    agent_transport: str = _get("AGENT_TRANSPORT", "local")          # local | a2a (call agents over A2A)
    a2a_url: str = _get("A2A_URL", "http://127.0.0.1:8765")         # where scripts.a2a_server listens
    a2a_token: str = _get("A2A_TOKEN", "")                           # optional bearer token for the A2A server
    mcp_transport: str = _get("MCP_TRANSPORT", "stdio")              # stdio (real MCP subprocess) | inprocess
    agent_config_store: str = _get("AGENT_CONFIG_STORE", "db")       # db (agent_registry table) | file

    # Groq prices in USD per million tokens (input, output), for cost per invoice. Defaults: GroqCloud list prices
    # (Oct 2026): gpt-oss-120b 0.15 / 0.60, gpt-oss-20b 0.075 / 0.30. Override: GROQ_PRICES="model=in/out;model=in/out"
    groq_prices: str = _get("GROQ_PRICES", "openai/gpt-oss-120b=0.15/0.60;openai/gpt-oss-20b=0.075/0.30")

    # Our own company (the buyer). Used to catch extractions that confuse buyer and supplier.
    buyer_name: str = _get("BUYER_NAME", "Kestrel Retail Group (Pvt) Ltd")

    # Paths
    data_dir: Path = ROOT / "data"
    docs_dir: Path = ROOT / "data" / "docs"          # generated document sets
    contracts_dir: Path = ROOT / "data" / "contracts"  # vendor contracts + amendments

    # Risk bands from the proposal (tune on dev split only)
    review_threshold: int = 20   # 0-19 auto, 20-49 review, 50+ escalate
    escalate_threshold: int = 50
    audit_sample_rate: float = 0.05
    high_value_threshold: float = float(_get("HIGH_VALUE_THRESHOLD", "25000"))  # invoices >= this -> senior


settings = Settings()


def require(*names: str) -> None:
    """Fail fast with a readable message if a required setting is empty."""
    missing = [n for n in names if not getattr(settings, n)]
    if missing:
        raise RuntimeError(
            f"Missing settings: {', '.join(missing)}. Fill them in your .env file."
        )
