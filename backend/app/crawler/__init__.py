"""FinOracle 内置金融制度增量采集引擎。"""

from app.crawler.adapters import (
    extract_csrc_channel_id,
    extract_csrc_search_payload,
    extract_gov_cn_article_markdown,
    extract_gov_cn_search_payload,
    extract_html_links,
    extract_links,
    extract_nfra_rules_payload,
    extract_pbc_article_markdown,
    extract_pbc_list_page,
    extract_safe_article_markdown,
    extract_safe_list_page,
    extract_szse_links,
)
from app.crawler.engine import (
    CrawledDocument,
    CrawlFailure,
    CrawlOutcome,
    crawl_source,
    url_digest,
)
from app.crawler.fetch import (
    CrawlConfig,
    Fetcher,
    FetcherProtocol,
    FetchResult,
    check_url,
    normalize_url,
    validate_host_ssrf,
)

__all__ = [
    "CrawlConfig",
    "CrawlFailure",
    "CrawlOutcome",
    "CrawledDocument",
    "FetchResult",
    "Fetcher",
    "FetcherProtocol",
    "check_url",
    "crawl_source",
    "extract_csrc_channel_id",
    "extract_csrc_search_payload",
    "extract_gov_cn_article_markdown",
    "extract_gov_cn_search_payload",
    "extract_html_links",
    "extract_links",
    "extract_nfra_rules_payload",
    "extract_pbc_article_markdown",
    "extract_pbc_list_page",
    "extract_safe_article_markdown",
    "extract_safe_list_page",
    "extract_szse_links",
    "normalize_url",
    "url_digest",
    "validate_host_ssrf",
]
