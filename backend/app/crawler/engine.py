"""内存态单次广度优先采集引擎：发现并下载金融制度 PDF 原件。"""

from __future__ import annotations

import hashlib
import re
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit

from app.crawler.adapters import (
    extract_csrc_channel_id,
    extract_csrc_policy_channel_ids,
    extract_csrc_search_payload,
    extract_flk_download_url,
    extract_flk_search_payload,
    extract_gov_cn_article_markdown,
    extract_gov_cn_search_payload,
    extract_links,
    extract_nfra_docinfo_payload,
    extract_nfra_rules_payload,
    extract_pbc_article_markdown,
    extract_pbc_list_page,
    extract_pbc_zoom_pdf_links,
    extract_safe_article_markdown,
    extract_safe_list_page,
)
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
    file_type: str = "pdf"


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
    skipped_existing: int = 0


SkipPredicate = Callable[[str, str | None], bool]


def url_digest(url: str) -> str:
    return hashlib.sha256(normalize_url(url).encode("utf-8")).hexdigest()


def _clean_title(title: str | None) -> str | None:
    if not title:
        return None
    collapsed = " ".join(title.split()).strip()
    return collapsed[:255] if collapsed else None


def _title_matches(
    title: str | None,
    include_re: re.Pattern[str] | None,
    exclude_re: re.Pattern[str] | None,
) -> bool:
    cleaned = _clean_title(title) or ""
    if include_re is not None and (not cleaned or not include_re.search(cleaned)):
        return False
    if exclude_re is not None and cleaned and exclude_re.search(cleaned):
        return False
    return True


_NFRA_RULES_SEARCH_PATH = "/cbircweb/solr/solrRulesSearch"
_NFRA_DOCINFO_PATH = "/cbircweb/DocInfo/SelectDocByItemIdAndChild"
_NFRA_PAGE_SIZE = 15
_NFRA_MAX_PAGES = 200
_CSRC_PAGE_SIZE = 20
_CSRC_MAX_PAGES = 30
_CSRC_POLICY_CHANNELS_PATH = "/getChannelList?channelCode=c106255"
_GOV_CN_SEARCH_PATH = "/search-gov/data"
_GOV_CN_PAGE_SIZE = 20
_GOV_CN_MAX_PAGES = 50
_PBC_MAX_PAGES = 30
_SAFE_MAX_PAGES = 30
_FLK_SEARCH_PATH = "/law-search/search/list"
_FLK_PAGE_SIZE = 20
_FLK_MAX_PAGES = 50
_FLK_DEFAULT_LAW_CODE_IDS = [101, 102, 110, 120, 130, 140, 150, 155, 160, 170, 180, 190, 195, 200]


def _discover_nfra_rules(
    *,
    base_url: str,
    depth: int,
    config: CrawlConfig,
    pattern: re.Pattern[str],
    title_include_re: re.Pattern[str] | None,
    title_exclude_re: re.Pattern[str] | None,
    fetcher: FetcherProtocol,
    resolver: HostResolver | None,
    seen: set[str],
    skipped_seen: set[str],
    should_skip: SkipPredicate | None,
    queue: deque[tuple[str, str | None, str | None, int]],
    outcome: CrawlOutcome,
) -> None:
    """分页调用国家金融监管总局接口：带 itemId 时抓取规范性文件栏目，否则抓取规章库。"""
    parsed = urlsplit(base_url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    query_params = dict(parse_qsl(parsed.query, keep_blank_values=True))
    item_id = (query_params.get("itemId") or query_params.get("itemid") or "").strip()

    if not item_id:
        post_json = getattr(fetcher, "post_json", None)
        if not callable(post_json):
            raise ValueError("当前抓取器不支持 NFRA 适配器所需的 POST JSON 请求")
        api_url = f"{origin}{_NFRA_RULES_SEARCH_PATH}"
    else:
        post_json = None
        api_url = f"{origin}{_NFRA_DOCINFO_PATH}"

    for page_no in range(1, _NFRA_MAX_PAGES + 1):
        if len(seen) >= config.max_tasks:
            break
        if item_id:
            page_url = f"{api_url}?{urlencode({'itemId': item_id, 'pageSize': str(_NFRA_PAGE_SIZE), 'pageIndex': str(page_no)})}"
            result = fetcher.get(page_url)
            text = result.body.decode(result.encoding, errors="replace")
            items, total = extract_nfra_docinfo_payload(text, origin, item_id=item_id)
        else:
            assert post_json is not None
            result = post_json(
                api_url,
                {
                    "keyWords": "",
                    "pageSize": str(_NFRA_PAGE_SIZE),
                    "pageNo": str(page_no),
                    "serchType": "",
                },
            )
            text = result.body.decode(result.encoding, errors="replace")
            items, total = extract_nfra_rules_payload(text, origin)
        if not items:
            break
        hit_limit = False
        for pdf_url, link_title, detail_url in items:
            try:
                target = check_url(
                    pdf_url,
                    config.allowed_hosts,
                    allow_private_ips=config.allow_private_ips,
                    resolver=resolver,
                )
            except ValueError:
                continue
            if not pattern.search(target):
                continue
            if not _title_matches(link_title, title_include_re, title_exclude_re):
                continue
            if target in seen or target in skipped_seen:
                continue
            if should_skip is not None and should_skip(target, _clean_title(link_title)):
                skipped_seen.add(target)
                outcome.skipped_existing += 1
                continue
            if len(seen) >= config.max_tasks:
                outcome.skipped_task_limit += 1
                hit_limit = True
                continue
            seen.add(target)
            queue.append((target, detail_url or base_url, link_title, depth + 1))
        if hit_limit or (total > 0 and page_no * _NFRA_PAGE_SIZE >= total):
            break


def _discover_csrc_channel(
    *,
    base_url: str,
    html_text: str,
    depth: int,
    config: CrawlConfig,
    pattern: re.Pattern[str],
    title_include_re: re.Pattern[str] | None,
    title_exclude_re: re.Pattern[str] | None,
    fetcher: FetcherProtocol,
    resolver: HostResolver | None,
    seen: set[str],
    skipped_seen: set[str],
    should_skip: SkipPredicate | None,
    queue: deque[tuple[str, str | None, str | None, int]],
    outcome: CrawlOutcome,
) -> None:
    """提取证监会政策栏目 channelId 并分页调用 `/searchList/{channelId}` 发现 PDF 原件。"""
    parsed = urlsplit(base_url)
    origin = f"{parsed.scheme}://{parsed.netloc}"

    channel_ids: list[str] = []
    if "zfxxgk_zdgk" in parsed.path.lower():
        menu_res = fetcher.get(f"{origin}{_CSRC_POLICY_CHANNELS_PATH}")
        menu_text = menu_res.body.decode(menu_res.encoding, errors="replace")
        channel_ids = extract_csrc_policy_channel_ids(menu_text)
    if not channel_ids:
        single_id = extract_csrc_channel_id(html_text)
        if single_id:
            channel_ids = [single_id]
    if not channel_ids:
        return

    for channel_id in channel_ids:
        for page_no in range(1, _CSRC_MAX_PAGES + 1):
            if len(seen) >= config.max_tasks:
                break
            api_url = (
                f"{origin}/searchList/{channel_id}"
                f"?_isAgg=true&_isJson=true&_pageSize={_CSRC_PAGE_SIZE}"
                f"&_template=index&_rangeTimeGte=&_channelName=&page={page_no}"
            )
            result = fetcher.get(api_url)
            text = result.body.decode(result.encoding, errors="replace")
            items, total = extract_csrc_search_payload(text, origin)
            if not items:
                break
            hit_limit = False
            for pdf_url, link_title, detail_url in items:
                try:
                    target = check_url(
                        pdf_url,
                        config.allowed_hosts,
                        allow_private_ips=config.allow_private_ips,
                        resolver=resolver,
                    )
                except ValueError:
                    continue
                if not pattern.search(target):
                    continue
                if not _title_matches(link_title, title_include_re, title_exclude_re):
                    continue
                if target in seen or target in skipped_seen:
                    continue
                if should_skip is not None and should_skip(
                    target, _clean_title(link_title)
                ):
                    skipped_seen.add(target)
                    outcome.skipped_existing += 1
                    continue
                if len(seen) >= config.max_tasks:
                    outcome.skipped_task_limit += 1
                    hit_limit = True
                    continue
                seen.add(target)
                queue.append((target, detail_url or base_url, link_title, depth + 1))
            if hit_limit or (total > 0 and page_no * _CSRC_PAGE_SIZE >= total):
                break


def _discover_gov_cn_policies(
    *,
    base_url: str,
    depth: int,
    config: CrawlConfig,
    pattern: re.Pattern[str],
    title_include_re: re.Pattern[str] | None,
    title_exclude_re: re.Pattern[str] | None,
    fetcher: FetcherProtocol,
    resolver: HostResolver | None,
    seen: set[str],
    skipped_seen: set[str],
    should_skip: SkipPredicate | None,
    queue: deque[tuple[str, str | None, str | None, int]],
    outcome: CrawlOutcome,
) -> None:
    """分页调用国务院政策文件库 `/search-gov/data` 检索接口，按种子查询条件发现政策正文页。"""
    parsed = urlsplit(base_url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    seed_params = dict(parse_qsl(parsed.query, keep_blank_values=True))
    has_subject = bool(seed_params.get("childtype") or seed_params.get("subchildtype"))
    base_params: dict[str, str] = {
        "t": seed_params.get("t")
        or ("zhengcelibrary_gw_bm" if has_subject else "zhengcelibrary"),
        "q": seed_params.get("q", ""),
        "sort": seed_params.get("sort") or "pubtime",
        "sortType": seed_params.get("sortType") or "1",
        "n": str(_GOV_CN_PAGE_SIZE),
    }
    for key in (
        "childtype",
        "subchildtype",
        "pcodeJiguan",
        "bmfl",
        "pubtimeyear",
        "tsbq",
        "orpro",
        "timetype",
        "mintime",
        "maxtime",
    ):
        if seed_params.get(key):
            base_params[key] = seed_params[key]

    # 多分类种子（如 1080 + 1081）时按剩余深度 0 种子均分本次配额，避免第一个分类占满 max_tasks
    remaining_depth0 = sum(1 for _u, _s, _t, d in queue if d == 0)
    remaining_budget = max(0, config.max_tasks - len(seen))
    per_seed_quota = (
        max(1, remaining_budget // (remaining_depth0 + 1))
        if remaining_depth0 > 0 and remaining_budget > 0
        else remaining_budget
    )
    enqueued_for_seed = 0

    for page_no in range(1, _GOV_CN_MAX_PAGES + 1):
        if len(seen) >= config.max_tasks or enqueued_for_seed >= per_seed_quota:
            break
        params = {**base_params, "p": str(page_no)}
        api_url = f"{origin}{_GOV_CN_SEARCH_PATH}?{urlencode(params)}"
        result = fetcher.get(api_url)
        text = result.body.decode(result.encoding, errors="replace")
        items, max_bucket_total = extract_gov_cn_search_payload(text, origin)
        if not items:
            break
        hit_limit = False
        for doc_url, link_title, detail_url in items:
            try:
                target = check_url(
                    doc_url,
                    config.allowed_hosts,
                    allow_private_ips=config.allow_private_ips,
                    resolver=resolver,
                )
            except ValueError:
                continue
            if not pattern.search(target):
                continue
            if not _title_matches(link_title, title_include_re, title_exclude_re):
                continue
            if target in seen or target in skipped_seen:
                continue
            if should_skip is not None and should_skip(target, _clean_title(link_title)):
                skipped_seen.add(target)
                outcome.skipped_existing += 1
                continue
            if len(seen) >= config.max_tasks:
                outcome.skipped_task_limit += 1
                hit_limit = True
                continue
            if enqueued_for_seed >= per_seed_quota:
                hit_limit = True
                break
            seen.add(target)
            queue.append((target, detail_url or base_url, link_title, depth + 1))
            enqueued_for_seed += 1
        if hit_limit or (
            max_bucket_total > 0 and page_no * _GOV_CN_PAGE_SIZE >= max_bucket_total
        ):
            break


def _discover_pbc_rules(
    *,
    base_url: str,
    html_text: str,
    depth: int,
    config: CrawlConfig,
    pattern: re.Pattern[str],
    title_include_re: re.Pattern[str] | None,
    title_exclude_re: re.Pattern[str] | None,
    fetcher: FetcherProtocol,
    resolver: HostResolver | None,
    seen: set[str],
    skipped_seen: set[str],
    should_skip: SkipPredicate | None,
    queue: deque[tuple[str, str | None, str | None, int]],
    outcome: CrawlOutcome,
) -> None:
    """分页遍历中国人民银行条法司栏目列表页，将匹配的新规章详情页加入队列。"""
    current_url = base_url
    current_html = html_text
    visited_pages: set[str] = {normalize_url(base_url)}

    for _page_idx in range(_PBC_MAX_PAGES):
        items, next_url = extract_pbc_list_page(current_html, current_url)
        if not items:
            break
        hit_limit = False
        for doc_url, link_title, list_page_url in items:
            try:
                target = check_url(
                    doc_url,
                    config.allowed_hosts,
                    allow_private_ips=config.allow_private_ips,
                    resolver=resolver,
                )
            except ValueError:
                continue
            if not pattern.search(target):
                continue
            if not _title_matches(link_title, title_include_re, title_exclude_re):
                continue
            if target in seen or target in skipped_seen:
                continue
            if should_skip is not None and should_skip(target, _clean_title(link_title)):
                skipped_seen.add(target)
                outcome.skipped_existing += 1
                continue
            if len(seen) >= config.max_tasks:
                outcome.skipped_task_limit += 1
                hit_limit = True
                continue
            seen.add(target)
            queue.append((target, list_page_url or base_url, link_title, depth + 1))

        if hit_limit or len(seen) >= config.max_tasks or not next_url:
            break
        try:
            validated_next = check_url(
                next_url,
                config.allowed_hosts,
                allow_private_ips=config.allow_private_ips,
                resolver=resolver,
            )
        except ValueError:
            break
        if validated_next in visited_pages:
            break
        visited_pages.add(validated_next)
        res = fetcher.get(validated_next)
        current_url = res.final_url or validated_next
        current_html = res.body.decode(res.encoding, errors="replace")


def _discover_safe_rules(
    *,
    base_url: str,
    html_text: str,
    depth: int,
    config: CrawlConfig,
    pattern: re.Pattern[str],
    title_include_re: re.Pattern[str] | None,
    title_exclude_re: re.Pattern[str] | None,
    fetcher: FetcherProtocol,
    resolver: HostResolver | None,
    seen: set[str],
    skipped_seen: set[str],
    should_skip: SkipPredicate | None,
    queue: deque[tuple[str, str | None, str | None, int]],
    outcome: CrawlOutcome,
) -> None:
    """分页遍历国家外汇管理局政策法规栏目列表页，将匹配的新法规详情页加入队列。"""
    current_url = base_url
    current_html = html_text
    visited_pages: set[str] = {normalize_url(base_url)}

    for _page_idx in range(_SAFE_MAX_PAGES):
        items, next_url = extract_safe_list_page(current_html, current_url)
        if not items:
            break
        hit_limit = False
        for doc_url, link_title, list_page_url in items:
            try:
                target = check_url(
                    doc_url,
                    config.allowed_hosts,
                    allow_private_ips=config.allow_private_ips,
                    resolver=resolver,
                )
            except ValueError:
                continue
            if not pattern.search(target):
                continue
            if not _title_matches(link_title, title_include_re, title_exclude_re):
                continue
            if target in seen or target in skipped_seen:
                continue
            if should_skip is not None and should_skip(target, _clean_title(link_title)):
                skipped_seen.add(target)
                outcome.skipped_existing += 1
                continue
            if len(seen) >= config.max_tasks:
                outcome.skipped_task_limit += 1
                hit_limit = True
                continue
            seen.add(target)
            queue.append((target, list_page_url or base_url, link_title, depth + 1))

        if hit_limit or len(seen) >= config.max_tasks or not next_url:
            break
        try:
            validated_next = check_url(
                next_url,
                config.allowed_hosts,
                allow_private_ips=config.allow_private_ips,
                resolver=resolver,
            )
        except ValueError:
            break
        if validated_next in visited_pages:
            break
        visited_pages.add(validated_next)
        res = fetcher.get(validated_next)
        current_url = res.final_url or validated_next
        current_html = res.body.decode(res.encoding, errors="replace")


def _parse_int_csv(raw: str | None, default: list[int]) -> list[int]:
    if not raw:
        return list(default)
    values: list[int] = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            values.append(int(part))
        except ValueError:
            continue
    return values or list(default)


def _discover_flk_laws(
    *,
    base_url: str,
    depth: int,
    config: CrawlConfig,
    pattern: re.Pattern[str],
    title_include_re: re.Pattern[str] | None,
    title_exclude_re: re.Pattern[str] | None,
    fetcher: FetcherProtocol,
    resolver: HostResolver | None,
    seen: set[str],
    skipped_seen: set[str],
    should_skip: SkipPredicate | None,
    queue: deque[tuple[str, str | None, str | None, int]],
    outcome: CrawlOutcome,
) -> None:
    """分页调用国家法律法规数据库 `/law-search/search/list` 发现现行有效法律 PDF。"""
    post_json = getattr(fetcher, "post_json", None)
    if not callable(post_json):
        raise ValueError("当前抓取器不支持 FLK 适配器所需的 POST JSON 请求")

    parsed = urlsplit(base_url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    api_url = f"{origin}{_FLK_SEARCH_PATH}"
    query_params = dict(parse_qsl(parsed.query, keep_blank_values=True))

    code_ids = _parse_int_csv(query_params.get("flfgCodeId"), _FLK_DEFAULT_LAW_CODE_IDS)
    sxx = _parse_int_csv(query_params.get("sxx"), [3])
    search_content = (query_params.get("searchContent") or "").strip()

    for page_no in range(1, _FLK_MAX_PAGES + 1):
        if len(seen) >= config.max_tasks:
            break
        body: dict[str, object] = {
            "searchRange": 1,
            "searchType": 2,
            "sxrq": [],
            "gbrq": [],
            "gbrqYear": [],
            "sxx": sxx,
            "flfgCodeId": code_ids,
            "pageNum": page_no,
            "pageSize": _FLK_PAGE_SIZE,
        }
        if search_content:
            body["searchContent"] = search_content
        result = post_json(api_url, body)
        text = result.body.decode(result.encoding, errors="replace")
        items, total = extract_flk_search_payload(text, origin)
        if not items:
            break
        hit_limit = False
        for download_meta_url, link_title, detail_url in items:
            try:
                target = check_url(
                    download_meta_url,
                    config.allowed_hosts,
                    allow_private_ips=config.allow_private_ips,
                    resolver=resolver,
                )
            except ValueError:
                continue
            if not pattern.search(target):
                continue
            if not _title_matches(link_title, title_include_re, title_exclude_re):
                continue
            if target in seen or target in skipped_seen:
                continue
            if should_skip is not None and should_skip(target, _clean_title(link_title)):
                skipped_seen.add(target)
                outcome.skipped_existing += 1
                continue
            if len(seen) >= config.max_tasks:
                outcome.skipped_task_limit += 1
                hit_limit = True
                continue
            seen.add(target)
            queue.append((target, detail_url or base_url, link_title, depth + 1))
        if hit_limit or (total > 0 and page_no * _FLK_PAGE_SIZE >= total):
            break


def crawl_source(
    config: CrawlConfig,
    *,
    fetcher: FetcherProtocol | None = None,
    resolver: HostResolver | None = None,
    should_skip: SkipPredicate | None = None,
) -> CrawlOutcome:
    """按广度优先策略遍历采集源，产出所有合法 PDF 原件与单条失败记录。"""
    pattern = re.compile(config.link_pattern)
    title_include_re = (
        re.compile(config.title_include_pattern)
        if config.title_include_pattern
        else None
    )
    title_exclude_re = (
        re.compile(config.title_exclude_pattern)
        if config.title_exclude_pattern
        else None
    )
    active_fetcher: FetcherProtocol = fetcher or Fetcher(config, resolver=resolver)
    outcome = CrawlOutcome()

    # queue item: (url, source_page_url, title, depth)
    queue: deque[tuple[str, str | None, str | None, int]] = deque()
    seen: set[str] = set()
    skipped_seen: set[str] = set()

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
            # 纯 API 驱动的发现型种子页直接调用结构化接口，避免无意义的 SPA 壳页面 404 或超时
            if depth == 0 and depth < config.max_depth:
                if config.adapter == "nfra":
                    _discover_nfra_rules(
                        base_url=url,
                        depth=depth,
                        config=config,
                        pattern=pattern,
                        title_include_re=title_include_re,
                        title_exclude_re=title_exclude_re,
                        fetcher=active_fetcher,
                        resolver=resolver,
                        seen=seen,
                        skipped_seen=skipped_seen,
                        should_skip=should_skip,
                        queue=queue,
                        outcome=outcome,
                    )
                    continue
                if config.adapter == "flk":
                    _discover_flk_laws(
                        base_url=url,
                        depth=depth,
                        config=config,
                        pattern=pattern,
                        title_include_re=title_include_re,
                        title_exclude_re=title_exclude_re,
                        fetcher=active_fetcher,
                        resolver=resolver,
                        seen=seen,
                        skipped_seen=skipped_seen,
                        should_skip=should_skip,
                        queue=queue,
                        outcome=outcome,
                    )
                    continue
                if (
                    config.adapter == "gov_cn"
                    and "policydocumentlibrary" in urlsplit(url).path.lower()
                ):
                    _discover_gov_cn_policies(
                        base_url=url,
                        depth=depth,
                        config=config,
                        pattern=pattern,
                        title_include_re=title_include_re,
                        title_exclude_re=title_exclude_re,
                        fetcher=active_fetcher,
                        resolver=resolver,
                        seen=seen,
                        skipped_seen=skipped_seen,
                        should_skip=should_skip,
                        queue=queue,
                        outcome=outcome,
                    )
                    continue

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
                resolved_source_url = (
                    final_url
                    if (
                        config.adapter == "szse"
                        and (source_page_url or "").endswith("/index.html")
                    )
                    else source_page_url
                )
                outcome.documents.append(
                    CrawledDocument(
                        download_url=final_url,
                        source_page_url=resolved_source_url,
                        title=_clean_title(title),
                        content_bytes=body,
                        sha256=digest,
                    )
                )
            elif (
                config.adapter == "flk"
                and depth > 0
                and "/law-search/download/pc" in urlsplit(url).path.lower()
            ):
                # 优先尝试 FLK 单栏 DOCX，规避 2018 年前《国务院公报》双栏扫描 PDF 串行乱码；
                # 若无 DOCX 或返回非 OOXML（如旧版 .doc），自动无缝回退至 PDF。
                file_body: bytes | None = None
                resolved_type = "pdf"
                docx_meta_url = (
                    url.replace("format=pdf", "format=docx", 1)
                    if "format=pdf" in url
                    else url
                    if "format=docx" in url
                    else None
                )
                if docx_meta_url is not None:
                    try:
                        if docx_meta_url == url:
                            docx_meta_text = body.decode(
                                result.encoding, errors="replace"
                            )
                        else:
                            docx_meta_res = active_fetcher.get(docx_meta_url)
                            docx_meta_text = docx_meta_res.body.decode(
                                docx_meta_res.encoding, errors="replace"
                            )
                        docx_signed = extract_flk_download_url(docx_meta_text)
                        if docx_signed:
                            validated_docx = check_url(
                                docx_signed,
                                config.allowed_hosts,
                                allow_private_ips=config.allow_private_ips,
                                resolver=resolver,
                            )
                            docx_file_res = active_fetcher.get(validated_docx)
                            if docx_file_res.body.startswith(b"PK\x03\x04"):
                                file_body = docx_file_res.body
                                resolved_type = "docx"
                    except Exception:
                        file_body = None

                if file_body is None:
                    meta_text = body.decode(result.encoding, errors="replace")
                    signed_url = extract_flk_download_url(meta_text)
                    if not signed_url and "format=docx" in url:
                        pdf_meta_url = url.replace("format=docx", "format=pdf", 1)
                        pdf_meta_res = active_fetcher.get(pdf_meta_url)
                        signed_url = extract_flk_download_url(
                            pdf_meta_res.body.decode(
                                pdf_meta_res.encoding, errors="replace"
                            )
                        )
                    if not signed_url:
                        raise ValueError("国家法律法规数据库未返回 PDF/DOCX 下载地址")
                    validated_signed = check_url(
                        signed_url,
                        config.allowed_hosts,
                        allow_private_ips=config.allow_private_ips,
                        resolver=resolver,
                    )
                    file_res = active_fetcher.get(validated_signed)
                    file_body = file_res.body
                    resolved_type = "pdf"
                    if not file_body.startswith(b"%PDF-"):
                        raise ValueError("FLK 下载链接未返回 PDF 原件")
                    if b"%%EOF" not in file_body[-2048:]:
                        raise ValueError("PDF 缺少结束标记")
                outcome.documents.append(
                    CrawledDocument(
                        download_url=normalize_url(url),
                        source_page_url=source_page_url,
                        title=_clean_title(title),
                        content_bytes=file_body,
                        sha256=hashlib.sha256(file_body).hexdigest(),
                        file_type=resolved_type,
                    )
                )
            elif urlsplit(url).path.lower().endswith(".pdf"):
                raise ValueError("PDF 链接未返回 PDF 原件")
            elif "html" in content_type:
                base_url = result.final_url or url
                text = body.decode(result.encoding, errors="replace")
                is_gov_cn_library = (
                    config.adapter == "gov_cn"
                    and "policydocumentlibrary" in urlsplit(base_url).path.lower()
                )
                if config.adapter == "gov_cn" and not is_gov_cn_library:
                    md_text = extract_gov_cn_article_markdown(text, title=title)
                    if md_text:
                        md_bytes = md_text.encode("utf-8")
                        final_url = normalize_url(base_url)
                        outcome.documents.append(
                            CrawledDocument(
                                download_url=final_url,
                                source_page_url=source_page_url or final_url,
                                title=_clean_title(title),
                                content_bytes=md_bytes,
                                sha256=hashlib.sha256(md_bytes).hexdigest(),
                                file_type="md",
                            )
                        )
                elif config.adapter == "pbc" and depth > 0:
                    resolved_title, md_text = extract_pbc_article_markdown(
                        text, title=title
                    )
                    if md_text:
                        md_bytes = md_text.encode("utf-8")
                        final_url = normalize_url(base_url)
                        outcome.documents.append(
                            CrawledDocument(
                                download_url=final_url,
                                source_page_url=final_url,
                                title=_clean_title(resolved_title or title),
                                content_bytes=md_bytes,
                                sha256=hashlib.sha256(md_bytes).hexdigest(),
                                file_type="md",
                            )
                        )
                    else:
                        # 早期历史文件详情页正文仅含扫描版 PDF 附件链接时，回退下载附件走 PDF/OCR 管线
                        for pdf_href in extract_pbc_zoom_pdf_links(text, base_url):
                            try:
                                pdf_target = check_url(
                                    pdf_href,
                                    config.allowed_hosts,
                                    allow_private_ips=config.allow_private_ips,
                                    resolver=resolver,
                                )
                            except ValueError:
                                continue
                            if pdf_target in seen or pdf_target in skipped_seen:
                                continue
                            if should_skip is not None and should_skip(
                                pdf_target, _clean_title(resolved_title or title)
                            ):
                                skipped_seen.add(pdf_target)
                                outcome.skipped_existing += 1
                                continue
                            # 详情页本身未产出正文，附件是该文章任务的正文替身，不再受 max_tasks 二次拦截
                            seen.add(pdf_target)
                            queue.append(
                                (pdf_target, base_url, resolved_title or title, depth + 1)
                            )
                elif config.adapter == "safe" and depth > 0:
                    resolved_title, md_text = extract_safe_article_markdown(
                        text, title=title
                    )
                    if md_text:
                        md_bytes = md_text.encode("utf-8")
                        final_url = normalize_url(base_url)
                        outcome.documents.append(
                            CrawledDocument(
                                download_url=final_url,
                                source_page_url=final_url,
                                title=_clean_title(resolved_title or title),
                                content_bytes=md_bytes,
                                sha256=hashlib.sha256(md_bytes).hexdigest(),
                                file_type="md",
                            )
                        )
                if depth < config.max_depth:
                    if config.adapter == "nfra":
                        _discover_nfra_rules(
                            base_url=base_url,
                            depth=depth,
                            config=config,
                            pattern=pattern,
                            title_include_re=title_include_re,
                            title_exclude_re=title_exclude_re,
                            fetcher=active_fetcher,
                            resolver=resolver,
                            seen=seen,
                            skipped_seen=skipped_seen,
                            should_skip=should_skip,
                            queue=queue,
                            outcome=outcome,
                        )
                    elif config.adapter == "csrc":
                        _discover_csrc_channel(
                            base_url=base_url,
                            html_text=text,
                            depth=depth,
                            config=config,
                            pattern=pattern,
                            title_include_re=title_include_re,
                            title_exclude_re=title_exclude_re,
                            fetcher=active_fetcher,
                            resolver=resolver,
                            seen=seen,
                            skipped_seen=skipped_seen,
                            should_skip=should_skip,
                            queue=queue,
                            outcome=outcome,
                        )
                    elif is_gov_cn_library:
                        _discover_gov_cn_policies(
                            base_url=base_url,
                            depth=depth,
                            config=config,
                            pattern=pattern,
                            title_include_re=title_include_re,
                            title_exclude_re=title_exclude_re,
                            fetcher=active_fetcher,
                            resolver=resolver,
                            seen=seen,
                            skipped_seen=skipped_seen,
                            should_skip=should_skip,
                            queue=queue,
                            outcome=outcome,
                        )
                    elif config.adapter == "pbc" and depth == 0:
                        _discover_pbc_rules(
                            base_url=base_url,
                            html_text=text,
                            depth=depth,
                            config=config,
                            pattern=pattern,
                            title_include_re=title_include_re,
                            title_exclude_re=title_exclude_re,
                            fetcher=active_fetcher,
                            resolver=resolver,
                            seen=seen,
                            skipped_seen=skipped_seen,
                            should_skip=should_skip,
                            queue=queue,
                            outcome=outcome,
                        )
                    elif config.adapter == "safe" and depth == 0:
                        _discover_safe_rules(
                            base_url=base_url,
                            html_text=text,
                            depth=depth,
                            config=config,
                            pattern=pattern,
                            title_include_re=title_include_re,
                            title_exclude_re=title_exclude_re,
                            fetcher=active_fetcher,
                            resolver=resolver,
                            seen=seen,
                            skipped_seen=skipped_seen,
                            should_skip=should_skip,
                            queue=queue,
                            outcome=outcome,
                        )
                    elif config.adapter == "flk" and depth == 0:
                        _discover_flk_laws(
                            base_url=base_url,
                            depth=depth,
                            config=config,
                            pattern=pattern,
                            title_include_re=title_include_re,
                            title_exclude_re=title_exclude_re,
                            fetcher=active_fetcher,
                            resolver=resolver,
                            seen=seen,
                            skipped_seen=skipped_seen,
                            should_skip=should_skip,
                            queue=queue,
                            outcome=outcome,
                        )
                    links = extract_links(config.adapter, text)
                    for href, link_title in links:
                        try:
                            target = check_url(
                                urljoin(base_url, href.strip()),
                                config.allowed_hosts,
                                allow_private_ips=config.allow_private_ips,
                                resolver=resolver,
                            )
                        except ValueError:
                            continue
                        if not pattern.search(target):
                            continue
                        if not _title_matches(link_title, title_include_re, title_exclude_re):
                            continue
                        if target in seen or target in skipped_seen:
                            continue
                        if should_skip is not None and should_skip(
                            target, _clean_title(link_title)
                        ):
                            skipped_seen.add(target)
                            outcome.skipped_existing += 1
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
