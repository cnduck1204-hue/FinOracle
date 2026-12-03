"""内存态单次广度优先采集引擎：发现并下载金融制度 PDF 原件。"""

from __future__ import annotations

import hashlib
import re
from collections import deque
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit

from app.crawler.adapters import extract_links
from app.crawler.fetch import (
    CrawlConfig,
    Fetcher,
    FetcherProtocol,
    HostResolver,
    check_url,
    normalize_url,
)


@dataclass(frozen=True)
class CrawledDocument:
    download_url: str
    source_page_url: str | None
    title: str | None
    content_bytes: bytes
    sha256: str


@dataclass(frozen=True)
class CrawlFailure:
    url: str
    source_page_url: str | None
    title: str | None
    error: str


@dataclass
class CrawlOutcome:
    documents: list[CrawledDocument] = field(default_factory=list)
    failures: list[CrawlFailure] = field(default_factory=list)
    skipped_task_limit: int = 0


def url_digest(url: str) -> str:
    return hashlib.sha256(normalize_url(url).encode("utf-8")).hexdigest()


def _clean_title(title: str | None) -> str | None:
    if not title:
        return None
    collapsed = " ".join(title.split()).strip()
    return collapsed[:255] if collapsed else None


def crawl_source(
    config: CrawlConfig,
    *,
    fetcher: FetcherProtocol | None = None,
    resolver: HostResolver | None = None,
) -> CrawlOutcome:
    """按广度优先策略遍历采集源，产出所有合法 PDF 原件与单条失败记录。"""
    pattern = re.compile(config.link_pattern)
    active_fetcher: FetcherProtocol = fetcher or Fetcher(config, resolver=resolver)
    outcome = CrawlOutcome()

    # queue item: (url, source_page_url, title, depth)
    queue: deque[tuple[str, str | None, str | None, int]] = deque()
    seen: set[str] = set()

    for seed in config.seeds:
        try:
            normalized = check_url(
                seed,
                config.allowed_hosts,
                allow_private_ips=config.allow_private_ips,
                resolver=resolver,
            )
        except ValueError as exc:
            outcome.failures.append(
                CrawlFailure(url=seed, source_page_url=None, title=None, error=str(exc))
            )
            continue
        if normalized not in seen:
            if len(seen) >= config.max_tasks:
                outcome.skipped_task_limit += 1
                continue
            seen.add(normalized)
            queue.append((normalized, None, None, 0))

    while queue:
        url, source_page_url, title, depth = queue.popleft()
        try:
            result = active_fetcher.get(url)
            body = result.body
            content_type = next(
                (v.lower() for k, v in result.headers.items() if k.lower() == "content-type"),
                "",
            )
            if body.startswith(b"%PDF-"):
                if b"%%EOF" not in body[-2048:]:
                    raise ValueError("PDF 缺少结束标记")
                digest = hashlib.sha256(body).hexdigest()
                final_url = normalize_url(result.final_url or url)
                outcome.documents.append(
                    CrawledDocument(
                        download_url=final_url,
                        source_page_url=source_page_url,
                        title=_clean_title(title),
                        content_bytes=body,
                        sha256=digest,
                    )
                )
            elif urlsplit(url).path.lower().endswith(".pdf"):
                raise ValueError("PDF 链接未返回 PDF 原件")
            elif "html" in content_type:
                if depth < config.max_depth:
                    text = body.decode(result.encoding, errors="replace")
                    links = extract_links(config.adapter, text)
                    base_url = result.final_url or url
                    for href, link_title in links:
                        try:
                            target = check_url(
                                urljoin(base_url, href),
                                config.allowed_hosts,
                                allow_private_ips=config.allow_private_ips,
                                resolver=resolver,
                            )
                        except ValueError:
                            continue
                        if not pattern.search(target):
                            continue
                        if target in seen:
                            continue
                        if len(seen) >= config.max_tasks:
                            outcome.skipped_task_limit += 1
                            continue
                        seen.add(target)
                        queue.append((target, base_url, link_title, depth + 1))
            else:
                raise ValueError("当前仅支持 HTML 和 PDF")
        except Exception as exc:
            outcome.failures.append(
                CrawlFailure(
                    url=url,
                    source_page_url=source_page_url,
                    title=_clean_title(title),
                    error=str(exc)[:1000],
                )
            )

    return outcome
