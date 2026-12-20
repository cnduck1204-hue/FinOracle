"""Private terminal-event metadata. Never project into API responses or prompts."""

import hashlib
import logging
import re
from contextlib import contextmanager
from contextvars import ContextVar

_search_owner: ContextVar[dict | None] = ContextVar("search_owner", default=None)
_sensitive = re.compile(
    r"password|passwd|密码|口令|秘钥|密钥|令牌|bearer\s|token\b|api[ _-]?key|authorization|sk-[\w-]{12,}|eyJ[\w-]+\.[\w-]+\.|\b1[3-9]\d{9}\b|\b\d{15,19}[Xx]?\b",
    re.I,
)


def safe_text(text: str) -> str:
    # Do not try to guess where a free-form credential ends.
    return "[redacted]" if _sensitive.search(text) else text


def safe_args(value):
    if isinstance(value, dict):
        return {k: safe_args(v) for k, v in value.items() if not _sensitive.search(k)}
    if isinstance(value, list):
        return [safe_args(v) for v in value]
    return safe_text(value) if isinstance(value, str) else value


@contextmanager
def capture_searches(owner: dict):
    token = _search_owner.set(owner)
    try:
        yield
    finally:
        _search_owner.reset(token)


def record_search(
    payload,
    response,
    version_ids,
    elapsed_ms,
    *,
    cache_hit,
    timing=None,
    embed_cache_hit=None,
):
    owner = _search_owner.get()
    if owner is None:
        return
    versions = sorted(map(str, version_ids))
    hits = [
        dict(rank=i, chunk_id=r.chunk_id, score=r.score)
        for i, r in enumerate(response.results, 1)
    ]
    owner.setdefault("searches", []).append(
        dict(
            request=safe_args(payload.model_dump(mode="json")),
            pipeline=response.pipeline,
            versions=len(versions),
            versions_sha256=hashlib.sha256("\n".join(versions).encode()).hexdigest(),
            hits=hits,
            elapsed_ms=round(elapsed_ms, 2),
            cache_hit=cache_hit,
            timing=timing,
            embed_cache_hit=embed_cache_hit,
        )
    )
    logging.getLogger(__name__).info(
        "chat_search_completed request_id=%s turn_id=%s tool_id=%s hits=%d",
        owner.get("request_id"),
        owner.get("turn_id"),
        owner.get("tool_id"),
        len(hits),
    )


def visible_sources(result, aliases):
    # Include repeated evidence_ids and references embedded in diff/relationship rows.
    markers = list(result.get("evidence_ids", []))
    markers.extend(row["id"] for row in result.get("evidence", []))
    markers.append(result.get("version_evidence_id"))
    markers.append((result.get("version_evidence") or {}).get("id"))
    for key in ("relations", "related_articles", "changes", "repealed_documents"):
        markers.extend(row.get("evidence_id") for row in result.get(key, []))
    return {alias: aliases[alias] for alias in markers if alias in aliases}


def citation_map(response, aliases, versions):
    numbers = {
        (c.chunk_id if c.kind == "chunk" else c.version.id): c.number
        for c in response.citations
    }
    return {
        alias: numbers.get(versions[key].version_id if key in versions else key)
        for alias, key in aliases.items()
    }
