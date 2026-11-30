"""Step 1 check: are Python, packages and every external service working?

Run from the project root:   python -m scripts.verify_env
"""
from __future__ import annotations

import importlib
import sys
import traceback

RESULTS: list[tuple[str, str, str]] = []  # (check, status, detail)


def record(name: str, ok: bool | None, detail: str = "") -> None:
    status = "PASS" if ok else ("WARN" if ok is None else "FAIL")
    RESULTS.append((name, status, detail))
    print(f"[{status}] {name}  {detail}")


def check(name: str, required: bool = True):
    """Decorator: run fn, record PASS / FAIL (or WARN if not required)."""
    def wrap(fn):
        try:
            detail = fn() or ""
            record(name, True, detail)
        except Exception as e:  # noqa: BLE001
            record(name, False if required else None, f"{type(e).__name__}: {e}")
            if "--debug" in sys.argv:
                traceback.print_exc()
        return fn
    return wrap


# ---------------------------------------------------------------- 1. Python + packages
@check("Python >= 3.10")
def _py():
    assert sys.version_info >= (3, 10), sys.version
    return sys.version.split()[0]


PACKAGES = {
    "langgraph": "langgraph", "langchain_core": "langchain-core", "langchain_groq": "langchain-groq",
    "langsmith": "langsmith", "langgraph.checkpoint.postgres": "langgraph-checkpoint-postgres",
    "psycopg": "psycopg", "fitz": "pymupdf", "unstructured_client": "unstructured-client",
    "pydantic": "pydantic", "dotenv": "python-dotenv", "requests": "requests",
    "rapidfuzz": "rapidfuzz", "tenacity": "tenacity", "mcp": "mcp",
    "streamlit": "streamlit", "pytest": "pytest",
}


@check("All packages importable")
def _pkgs():
    missing = []
    for mod, pip_name in PACKAGES.items():
        try:
            importlib.import_module(mod)
        except Exception:  # noqa: BLE001
            missing.append(pip_name)
    assert not missing, "pip install " + " ".join(missing)
    return f"{len(PACKAGES)} packages"


# ---------------------------------------------------------------- 2. .env
from ledgerguard.config import settings  # noqa: E402

KEYS = ["groq_api_key", "jina_api_key", "db_url", "langsmith_api_key", "unstructured_api_key"]


@check(".env keys filled")
def _env():
    missing = [k for k in KEYS if not getattr(settings, k)]
    assert not missing, f"empty in .env: {missing}"
    assert "YOURPASSWORD" not in settings.db_url, "SUPABASE_DB_URL still has the placeholder"
    return "all 5 keys present"


# ---------------------------------------------------------------- 3. Groq
@check("Groq chat model")
def _groq():
    from ledgerguard.llm import get_llm
    out = get_llm().invoke("Reply with exactly the word: OK").content
    assert "OK" in out.upper(), out
    return f"{settings.groq_model} -> {out.strip()[:30]!r}"


@check("Groq structured output (needed by the extractor)")
def _groq_struct():
    from pydantic import BaseModel
    from ledgerguard.llm import structured_llm

    class Line(BaseModel):
        item: str
        quantity: int
        unit_price: float

    r = structured_llm(Line).invoke("Extract: '12 boxes of A4 paper at 4.50 each'")
    assert r.quantity == 12 and abs(r.unit_price - 4.5) < 1e-6, r
    return f"{r}"


@check("Groq fast model", required=False)
def _groq_fast():
    from ledgerguard.llm import get_llm
    out = get_llm(fast=True).invoke("Reply with exactly the word: OK").content
    return f"{settings.groq_fast_model} -> {out.strip()[:30]!r}"


# ---------------------------------------------------------------- 4. Jina
@check("Jina embeddings")
def _jina():
    from ledgerguard.embeddings import embed, embed_query
    v = embed(["Unit price is USD 4.50 per box."])
    q = embed_query("what is the unit price?")
    assert len(v[0]) == settings.embed_dim == len(q), (len(v[0]), settings.embed_dim)
    return f"{settings.jina_model}, dim={len(v[0])}"


# ---------------------------------------------------------------- 5. Supabase
@check("Supabase Postgres connection")
def _db():
    from ledgerguard.db import fetch_one
    row = fetch_one("select version() as v")
    return row["v"][:40]


@check("pgvector extension available")
def _pgvector():
    from ledgerguard.db import fetch_one
    row = fetch_one("select name, default_version from pg_available_extensions where name='vector'")
    assert row, "pgvector not available on this database"
    return f"vector {row['default_version']} (enabled in Step 2)"


# ---------------------------------------------------------------- 6. PyMuPDF + Unstructured
def _tiny_pdf() -> bytes:
    import fitz
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), "1. PRICING", fontsize=14)
    page.insert_text((72, 100), "The unit price for A4 paper is USD 4.50 per box.", fontsize=11)
    page.insert_text((72, 140), "2. PAYMENT TERMS", fontsize=14)
    page.insert_text((72, 168), "Payment is due within 30 days (Net 30).", fontsize=11)
    data = doc.tobytes()
    doc.close()
    return data


@check("PyMuPDF create + read PDF")
def _fitz():
    import fitz
    doc = fitz.open(stream=_tiny_pdf(), filetype="pdf")
    text = doc[0].get_text()
    assert "Net 30" in text
    return f"{len(doc)} page, {len(text)} chars"


@check("Unstructured API partition + chunk_by_title", required=False)
def _unstructured():
    from unstructured_client import UnstructuredClient
    client = UnstructuredClient(api_key_auth=settings.unstructured_api_key,
                                server_url=settings.unstructured_api_url)
    res = client.general.partition(request={
        "partition_parameters": {
            "files": {"content": _tiny_pdf(), "file_name": "test.pdf"},
            "strategy": "fast",
            "chunking_strategy": "by_title",
        }
    })
    els = res.elements or []
    assert els, "no elements returned"
    return f"{len(els)} chunks, first: {els[0]['text'][:40]!r}"


# ---------------------------------------------------------------- 7. LangSmith
@check("LangSmith API key + tracing")
def _langsmith():
    import os
    from langsmith import Client
    from ledgerguard.observability import enabled, status
    assert enabled(), f"tracing is {status()}"
    os.environ.setdefault("LANGSMITH_PROJECT", settings.langsmith_project)
    projects = list(Client().list_projects(limit=5))
    return f"connected, {len(projects)} project(s) visible; traces go to '{settings.langsmith_project}'"


# ---------------------------------------------------------------- summary
if __name__ == "__main__":
    fails = [r for r in RESULTS if r[1] == "FAIL"]
    warns = [r for r in RESULTS if r[1] == "WARN"]
    print("\n" + "=" * 60)
    print(f"PASS {len(RESULTS) - len(fails) - len(warns)} | WARN {len(warns)} | FAIL {len(fails)}")
    if fails:
        print("Fix the FAIL lines above, then re-run. Add --debug for full tracebacks.")
        sys.exit(1)
    print("Environment ready. Open LangSmith -> project 'ledgerguard' to see the Groq traces.")
