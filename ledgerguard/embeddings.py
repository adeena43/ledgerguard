"""Jina embeddings via the REST API (no extra SDK needed)."""
from __future__ import annotations

from typing import Literal

import requests
from tenacity import retry, stop_after_attempt, wait_exponential

from .config import require, settings
from .observability import step

JINA_URL = "https://api.jina.ai/v1/embeddings"
Task = Literal["retrieval.passage", "retrieval.query"]


@retry(stop=stop_after_attempt(4), wait=wait_exponential(min=1, max=10))
def _embed_batch(texts: list[str], task: Task) -> list[list[float]]:
    resp = requests.post(
        JINA_URL,
        headers={"Authorization": f"Bearer {settings.jina_api_key}"},
        json={
            "model": settings.jina_model,
            "task": task,
            "dimensions": settings.embed_dim,
            "input": texts,
        },
        timeout=60,
    )
    resp.raise_for_status()
    data = sorted(resp.json()["data"], key=lambda d: d["index"])
    return [d["embedding"] for d in data]


@step("jina_embed", "embedding", inputs=lambda i: {"texts": len(i.get("texts") or []), "task": i.get("task"),
                                                   "first": (i.get("texts") or [""])[0][:200]},
      outputs=lambda v: {"vectors": len(v), "dim": len(v[0]) if v else 0})
def embed(texts: list[str], task: Task = "retrieval.passage", batch: int = 64) -> list[list[float]]:
    """Use task='retrieval.passage' for chunks you store, 'retrieval.query' for search queries."""
    require("jina_api_key")
    out: list[list[float]] = []
    for i in range(0, len(texts), batch):
        out.extend(_embed_batch(texts[i : i + batch], task))
    return out


def embed_query(text: str) -> list[float]:
    return embed([text], task="retrieval.query")[0]
