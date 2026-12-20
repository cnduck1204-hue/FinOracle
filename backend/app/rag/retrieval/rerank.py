"""条文级 Cross-Encoder 精排（Reranker）。

支持两种主流协议，按 RERANK_BASE_URL 自动适配：
1. DashScope 原生精排接口（`.../services/rerank/text-rerank/text-rerank`，如 `gte-rerank-v2`）；
2. 标准 `/rerank` JSON 接口（兼容本地 BGE-Reranker / TEI / vLLM / SiliconFlow / Jina / Cohere）。

精排作为可选后处理，通过 RERANK_ENABLED、单次请求参数 `rerank` 或对照方案 `graph-hybrid-rerank`
控制；调用失败时由检索服务优雅降级为精排前顺序，不影响检索可用性。
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import Protocol

import httpx

from app.core.config import RerankSettings, get_rerank_settings


@dataclass(frozen=True, slots=True)
class RerankHit:
    index: int
    score: float


class RerankerProvider(Protocol):
    configured: bool
    model_id: str

    async def rerank(
        self, query: str, documents: Sequence[str], *, top_n: int
    ) -> list[RerankHit]: ...


class HttpReranker:
    """基于 HTTP 的 Cross-Encoder 精排客户端。"""

    def __init__(
        self,
        settings: RerankSettings,
        *,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.settings = settings
        self._external_client = client
        self._client: httpx.AsyncClient | None = client

    @property
    def configured(self) -> bool:
        return self.settings.configured

    @property
    def model_id(self) -> str:
        return self.settings.rerank_model

    @property
    def score_domain(self) -> str:
        return self.settings.rerank_score_domain

    @property
    def _is_dashscope_native(self) -> bool:
        return "services/rerank/text-rerank" in self.settings.rerank_base_url

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=self.settings.rerank_timeout_seconds
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None and self._client is not self._external_client:
            await self._client.aclose()
            self._client = None

    async def rerank(
        self, query: str, documents: Sequence[str], *, top_n: int
    ) -> list[RerankHit]:
        if not documents or top_n <= 0:
            return []
        if not self.configured:
            raise RuntimeError("Reranker is not configured")

        effective_top_n = min(top_n, len(documents))
        headers = {"Content-Type": "application/json"}
        if api_key := self.settings.effective_api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        if self._is_dashscope_native:
            url = self.settings.rerank_base_url
            payload = {
                "model": self.settings.rerank_model,
                "input": {
                    "query": query,
                    "documents": list(documents),
                },
                "parameters": {
                    "return_documents": False,
                    "top_n": effective_top_n,
                },
            }
        else:
            url = self.settings.rerank_base_url
            if not url.endswith("/rerank"):
                url = f"{url}/rerank"
            payload = {
                "model": self.settings.rerank_model,
                "query": query,
                "documents": list(documents),
                "top_n": effective_top_n,
                "return_documents": False,
            }

        response = await self._http().post(url, headers=headers, json=payload)
        response.raise_for_status()
        data = response.json()

        raw_results = (
            data.get("output", {}).get("results", [])
            if self._is_dashscope_native
            else data.get("results", [])
        )
        hits: list[RerankHit] = []
        seen: set[int] = set()
        for item in raw_results:
            idx = int(item["index"])
            if idx < 0 or idx >= len(documents) or idx in seen:
                continue
            seen.add(idx)
            raw_score = item.get("relevance_score", item.get("score"))
            if isinstance(raw_score, bool) or not isinstance(
                raw_score, (float, int, str)
            ):
                raise ValueError("Invalid reranker score")
            score = float(raw_score)
            if not math.isfinite(score):
                raise ValueError("Invalid reranker score")
            hits.append(RerankHit(index=idx, score=score))
        hits.sort(key=lambda item: (-item.score, item.index))
        return hits[:effective_top_n]


@lru_cache
def get_reranker() -> HttpReranker:
    return HttpReranker(get_rerank_settings())


async def close_reranker() -> None:
    if get_reranker.cache_info().currsize:
        await get_reranker().aclose()
    get_reranker.cache_clear()
