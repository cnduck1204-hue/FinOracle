"""检索与查询向量两层 Redis 热点缓存。

1. Query Embedding 缓存：按 (model_id, 规范化查询) 缓存查询向量，省去重复的外部 Embedding HTTP 往返；
2. 高频检索结果缓存：缓存键同时绑定知识库发布版本号（kb_version）与本次可见版本集合摘要，
   任何发布/下架操作均递增 kb_version 使其立即失效，杜绝下架制度脏读。

所有 Redis 读写均做异常降级：Redis 不可用时静默回退到无缓存路径，不影响检索可用性。
"""

import asyncio
import json
import logging
import re
from collections.abc import Sequence
from datetime import date
from hashlib import sha256
from typing import Any
from uuid import UUID
from weakref import WeakKeyDictionary

from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import RedisError

from app.core.config import SearchCacheSettings, get_search_cache_settings, get_settings
from app.schemas.search import SearchResponse

logger = logging.getLogger(__name__)

_KB_VERSION_KEY = "finoracle:v1:rag:kb_version"
_EMBED_PREFIX = "finoracle:v1:rag:embed:"
_SEARCH_PREFIX = "finoracle:v1:rag:search:"
_MATCH_VERSION = "match-v3"
_LOOP_CLIENTS: WeakKeyDictionary[asyncio.AbstractEventLoop, Redis] = WeakKeyDictionary()


def _loop_redis() -> Redis:
    """按当前事件循环复用独立 Redis 连接池，避免跨循环关闭污染全局 auth redis_client。"""
    loop = asyncio.get_running_loop()
    client = _LOOP_CLIENTS.get(loop)
    if client is None:
        settings = get_settings()
        client = Redis(
            host=settings.redis_host,
            port=settings.redis_port,
            db=settings.redis_db,
            decode_responses=True,
            socket_connect_timeout=2,
            socket_timeout=2,
            health_check_interval=30,
            retry=Retry(NoBackoff(), 0),
        )
        _LOOP_CLIENTS[loop] = client
    return client


def normalize_cache_query(query: str) -> str:
    """规范化查询文本：去除首尾空白并合并连续空白，提高热点命中率。"""
    return re.sub(r"\s+", " ", query.strip())


class SearchCache:
    """封装 Query Embedding 与检索结果两层 Redis 缓存。"""

    def __init__(
        self,
        cache: Any = None,
        settings: SearchCacheSettings | None = None,
    ) -> None:
        self._cache = cache
        self.settings = settings or get_search_cache_settings()

    @property
    def cache(self) -> Any:
        return self._cache if self._cache is not None else _loop_redis()

    @property
    def enabled(self) -> bool:
        return self.settings.search_cache_enabled

    @staticmethod
    def embed_key(model_id: str, query: str) -> str:
        norm = normalize_cache_query(query)
        digest = sha256(f"{model_id}\0{norm}".encode()).hexdigest()
        return f"{_EMBED_PREFIX}{digest}"

    async def get_embedding(self, model_id: str, query: str) -> list[float] | None:
        if not self.enabled:
            return None
        try:
            raw = await self.cache.get(self.embed_key(model_id, query))
            if not raw:
                return None
            data = json.loads(raw)
            if isinstance(data, list) and data:
                return [float(x) for x in data]
        except (RedisError, OSError, RuntimeError, ValueError, TypeError) as error:
            logger.debug("embed_cache_read_failed: %s", type(error).__name__)
        return None

    async def set_embedding(
        self, model_id: str, query: str, vector: Sequence[float]
    ) -> None:
        if not self.enabled or not vector:
            return
        try:
            await self.cache.set(
                self.embed_key(model_id, query),
                json.dumps(list(vector), separators=(",", ":")),
                ex=self.settings.embed_cache_ttl_seconds,
            )
        except (RedisError, OSError, RuntimeError, ValueError, TypeError) as error:
            logger.debug("embed_cache_write_failed: %s", type(error).__name__)

    async def get_kb_version(self) -> int:
        if not self.enabled:
            return 0
        try:
            raw = await self.cache.get(_KB_VERSION_KEY)
            return int(raw) if raw is not None else 0
        except (RedisError, OSError, RuntimeError, ValueError, TypeError):
            return 0

    async def bump_kb_version(self) -> int | None:
        """发布/下架制度时递增知识库版本号，使旧版本检索缓存立即失效。"""
        if not self.enabled:
            return None
        try:
            return int(await self.cache.incr(_KB_VERSION_KEY))
        except (RedisError, OSError, RuntimeError, ValueError, TypeError) as error:
            logger.warning("kb_version_bump_failed: %s", type(error).__name__)
            return None

    @staticmethod
    def search_key(
        kb_version: int,
        *,
        pipeline: str,
        query: str,
        version_ids: Sequence[UUID],
        top_k: int,
        include_repealed: bool,
        include_not_yet_effective: bool,
        validity_status: str | None,
        use_rerank: bool,
        embed_model_id: str | None = None,
        rerank_model: str | None = None,
        rerank_score_domain: str = "unknown",
        temporal_mode: str | None = None,
        as_of: date | None = None,
    ) -> str:
        payload_dict: dict[str, Any] = {
            "v": kb_version,
            "p": pipeline,
            "q": normalize_cache_query(query),
            "vids": sorted(str(vid) for vid in version_ids),
            "k": top_k,
            "rep": include_repealed,
            "fut": include_not_yet_effective,
            "vs": validity_status,
            "rr": use_rerank,
            "domain": rerank_score_domain,
            "mode": temporal_mode,
            "scoring": _MATCH_VERSION,
        }
        if embed_model_id is not None:
            payload_dict["em"] = embed_model_id
        if rerank_model is not None:
            payload_dict["rm"] = rerank_model
        if as_of is not None:
            payload_dict["as_of"] = as_of.isoformat()
        payload = json.dumps(
            payload_dict,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )
        digest = sha256(payload.encode("utf-8")).hexdigest()
        return f"{_SEARCH_PREFIX}v{kb_version}:{digest}"

    async def get_search(self, key: str) -> SearchResponse | None:
        if not self.enabled:
            return None
        try:
            raw = await self.cache.get(key)
            if not raw:
                return None
            return SearchResponse.model_validate_json(raw)
        except (RedisError, OSError, RuntimeError, ValueError, TypeError) as error:
            logger.debug("search_cache_read_failed: %s", type(error).__name__)
            return None

    async def set_search(self, key: str, response: SearchResponse) -> None:
        if not self.enabled:
            return
        try:
            await self.cache.set(
                key,
                response.model_dump_json(),
                ex=self.settings.search_cache_ttl_seconds,
            )
        except (RedisError, OSError, RuntimeError, ValueError, TypeError) as error:
            logger.debug("search_cache_write_failed: %s", type(error).__name__)


def get_search_cache() -> SearchCache:
    return SearchCache()


async def invalidate_search_cache() -> None:
    await get_search_cache().bump_kb_version()
