# LedgerGuard - one container: Streamlit UI + agents + LangGraph supervisor + MCP server (subprocess).
# Supabase, Groq, Jina, Unstructured and LangSmith are external services: their keys come from environment
# variables (Hugging Face: Space settings -> Variables and secrets; docker run: --env-file .env).
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    PORT=7860 MCP_TRANSPORT=stdio AGENT_CONFIG_STORE=db

# Hugging Face Spaces run the container as user 1000; the app writes under data/ (uploads, outbox, logs, cache)
RUN useradd -m -u 1000 app
WORKDIR /app
COPY --chown=app:app requirements.txt .
RUN pip install -r requirements.txt
COPY --chown=app:app . .
RUN mkdir -p data/docs data/contracts data/outbox data/logs data/cache && chown -R app:app /app
USER app

EXPOSE 7860
HEALTHCHECK CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:7860/_stcore/health')"
# XSRF/CORS off: Hugging Face shows the app inside an iframe, where Streamlit's upload check would block PDFs.
# Access is protected by APP_PASSWORD instead (set it as a secret).
CMD streamlit run ui/Home.py --server.port=${PORT} --server.address=0.0.0.0 --server.headless=true \
    --server.enableXsrfProtection=false --server.enableCORS=false --browser.gatherUsageStats=false
