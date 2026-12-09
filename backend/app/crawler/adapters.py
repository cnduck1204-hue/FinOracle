"""提取已下载网页中的站点链接（纯文本解析，不执行网页脚本）。"""

from __future__ import annotations

import html
import json
import re
from collections.abc import Callable
from html.parser import HTMLParser
from urllib.parse import quote, urljoin

ExtractedLink = tuple[str, str]
StructuredRuleItem = tuple[str, str, str | None]
NfraRuleItem = StructuredRuleItem
AdapterExtractor = Callable[[str], list[ExtractedLink]]

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_CSRC_INPUT_CHANNEL_RE = re.compile(
    r"<input\b(?=[^>]*\bid\s*=\s*['\"]channelid['\"])[^>]*\bvalue\s*=\s*['\"]([a-zA-Z0-9_-]+)['\"]",
    re.I,
)
_CSRC_META_CHANNEL_RE = re.compile(
    r"<meta\b(?=[^>]*\bname\s*=\s*['\"]channelid['\"])[^>]*\bcontent\s*=\s*['\"]([a-zA-Z0-9_-]+)['\"]",
    re.I,
)


class _HtmlLinkParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.links: list[ExtractedLink] = []
        self._href: str | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            self._href = dict(attrs).get("href")
            self._text = []

    def handle_data(self, data: str) -> None:
        if self._href:
            self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._href:
            self.links.append((self._href, "".join(self._text).strip()))
            self._href = None
            self._text = []


def extract_html_links(text: str) -> list[ExtractedLink]:
    """提取标准 HTML `<a href>` 链接及锚文本。"""
    parser = _HtmlLinkParser()
    parser.feed(text)
    return parser.links


def extract_szse_links(text: str) -> list[ExtractedLink]:
    """提取深交所规则页面 `<script>` 中的 `var curHref` / `var curTitle`。"""
    links: list[ExtractedLink] = []
    for script in re.findall(r"<script\b[^>]*>(.*?)</script>", text, re.S | re.I):
        # 只移除整行注释，避免破坏字符串中的 https://
        cleaned = re.sub(r"^\s*//.*$", "", script, flags=re.M)
        href = re.search(r"\bvar\s+curHref\s*=\s*(['\"])(.*?)\1", cleaned, re.S)
        title = re.search(r"\bvar\s+curTitle\s*=\s*(['\"])(.*?)\1", cleaned, re.S)
        if href:
            links.append(
                (
                    html.unescape(href.group(2)),
                    html.unescape(title.group(2)).strip() if title else "",
                )
            )
    return links


def extract_nfra_rules_payload(
    text: str,
    origin: str,
) -> tuple[list[NfraRuleItem], int]:
    """解析国家金融监管总局规章库 `/cbircweb/solr/solrRulesSearch` 返回的 JSON。"""
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError("NFRA 规章列表接口返回无效 JSON") from exc
    if not isinstance(payload, dict):
        raise ValueError("NFRA 规章列表接口响应格式异常")
    rpt_code = payload.get("rptCode")
    if rpt_code not in (200, "200"):
        raise ValueError(f"NFRA 规章列表接口返回异常状态: {rpt_code}")
    data = payload.get("data")
    if not isinstance(data, dict):
        return [], 0
    raw_total = data.get("total", 0)
    try:
        total = max(0, int(raw_total))
    except (TypeError, ValueError):
        total = 0
    raw_lists = data.get("lists")
    if not isinstance(raw_lists, list):
        return [], total

    base = origin.rstrip("/")
    items: list[NfraRuleItem] = []
    for entry in raw_lists:
        if not isinstance(entry, dict):
            continue
        doc_id = str(entry.get("docId") or "").strip()
        if not doc_id:
            continue
        raw_title = str(entry.get("docTitle") or entry.get("docSubtitle") or "")
        title = html.unescape(_HTML_TAG_RE.sub("", raw_title)).strip()
        pdf_url = f"{base}/cbircweb/download/downloadguizPdf?docId={quote(doc_id, safe='')}"
        item_id = str(entry.get("itemId") or "").strip()
        detail_url = (
            f"{base}/cn/view/pages/rulesDetail.html"
            f"?docId={quote(doc_id, safe='')}&itemId={quote(item_id, safe='')}"
            if item_id
            else None
        )
        items.append((pdf_url, title, detail_url))
    return items, total


def extract_nfra_docinfo_payload(
    text: str,
    origin: str,
    *,
    item_id: str | None = None,
) -> tuple[list[NfraRuleItem], int]:
    """解析国家金融监管总局栏目文档接口 `/cbircweb/DocInfo/SelectDocByItemIdAndChild` 返回的 JSON。"""
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError("NFRA 栏目列表接口返回无效 JSON") from exc
    if not isinstance(payload, dict):
        raise ValueError("NFRA 栏目列表接口响应格式异常")
    rpt_code = payload.get("rptCode")
    if rpt_code not in (200, "200"):
        raise ValueError(f"NFRA 栏目列表接口返回异常状态: {rpt_code}")
    data = payload.get("data")
    if not isinstance(data, dict):
        return [], 0
    raw_total = data.get("total", 0)
    try:
        total = max(0, int(raw_total))
    except (TypeError, ValueError):
        total = 0
    raw_rows = data.get("rows")
    if not isinstance(raw_rows, list):
        return [], total

    base = origin.rstrip("/")
    items: list[NfraRuleItem] = []
    for entry in raw_rows:
        if not isinstance(entry, dict):
            continue
        doc_id = str(entry.get("docId") or "").strip()
        if not doc_id:
            continue
        raw_title = str(entry.get("docSubtitle") or entry.get("docTitle") or "")
        title = html.unescape(_HTML_TAG_RE.sub("", raw_title)).strip()
        pdf_url = f"{base}/cbircweb/download/downloadPdf?docId={quote(doc_id, safe='')}"
        resolved_item_id = str(entry.get("itemId") or item_id or "").strip()
        detail_url = (
            f"{base}/cn/view/pages/ItemDetail.html"
            f"?docId={quote(doc_id, safe='')}&itemId={quote(resolved_item_id, safe='')}"
            if resolved_item_id
            else f"{base}/cn/view/pages/ItemDetail.html?docId={quote(doc_id, safe='')}"
        )
        items.append((pdf_url, title, detail_url))
    return items, total


def extract_csrc_channel_id(text: str) -> str | None:
    """从证监会页面提取栏目 channelid（优先主动公开隐藏域，其次 meta 标签）。"""
    match = _CSRC_INPUT_CHANNEL_RE.search(text) or _CSRC_META_CHANNEL_RE.search(text)
    if not match:
        return None
    channel_id = match.group(1).strip()
    return channel_id or None


def extract_csrc_policy_channel_ids(text: str) -> list[str]:
    """解析证监会 `/getChannelList?channelCode=c106255` 返回的政策子栏目 channelId 列表。"""
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError("CSRC 政策栏目接口返回无效 JSON") from exc
    if not isinstance(payload, dict):
        return []
    results = payload.get("results")
    if not isinstance(results, dict):
        return []
    ids: list[str] = []
    children = results.get("children")
    if isinstance(children, list):
        for child in children:
            if isinstance(child, dict):
                cid = str(child.get("channelId") or "").strip()
                if cid and cid not in ids:
                    ids.append(cid)
    if not ids:
        root_id = str(results.get("channelId") or "").strip()
        if root_id:
            ids.append(root_id)
    return ids


def extract_csrc_search_payload(
    text: str,
    origin: str,
) -> tuple[list[StructuredRuleItem], int]:
    """解析中国证监会 `/searchList/{channelId}` 返回的 JSON 列表及 PDF 附件。"""
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError("CSRC 检索接口返回无效 JSON") from exc
    if not isinstance(payload, dict):
        raise ValueError("CSRC 检索接口响应格式异常")
    data = payload.get("data")
    if not isinstance(data, dict):
        return [], 0
    raw_total = data.get("total", 0)
    try:
        total = max(0, int(raw_total))
    except (TypeError, ValueError):
        total = 0
    results = data.get("results")
    if not isinstance(results, list):
        return [], total

    base = origin.rstrip("/") + "/"
    items: list[StructuredRuleItem] = []
    for entry in results:
        if not isinstance(entry, dict):
            continue
        raw_title = str(entry.get("title") or "")
        article_title = html.unescape(_HTML_TAG_RE.sub("", raw_title)).strip()
        raw_detail_url = str(entry.get("url") or "").strip()
        detail_url = urljoin(base, raw_detail_url) if raw_detail_url else None

        res_list = entry.get("resList")
        if not isinstance(res_list, list):
            continue
        pdf_resources: list[tuple[str, str]] = []
        for res in res_list:
            if not isinstance(res, dict):
                continue
            file_path = str(res.get("filePath") or "").strip()
            if not file_path or not file_path.lower().endswith(".pdf"):
                continue
            raw_res_title = str(res.get("title") or res.get("fileName") or "").strip()
            res_title = re.sub(r"\.pdf$", "", raw_res_title, flags=re.I).strip()
            pdf_resources.append((urljoin(base, file_path), res_title))

        for pdf_url, res_title in pdf_resources:
            if len(pdf_resources) == 1 and article_title:
                title = article_title
            else:
                title = res_title or article_title
            items.append((pdf_url, title, detail_url))
    return items, total


class _GovCnArticleParser(HTMLParser):
    """提取中国政府网政策详情页正文（#UCAP-CONTENT / .trs_editor_view）并转为纯 Markdown 文本。"""

    _BLOCK_TAGS = frozenset(
        {"p", "div", "section", "article", "h1", "h2", "h3", "h4", "h5", "h6", "li", "tr", "blockquote"}
    )
    _SKIP_TAGS = frozenset({"script", "style", "noscript"})

    def __init__(self) -> None:
        super().__init__()
        self._capture_depth = 0
        self._skip_depth = 0
        self._chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_lower = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if self._capture_depth == 0:
            elem_id = attr_map.get("id", "")
            classes = set(attr_map.get("class", "").split())
            if elem_id == "UCAP-CONTENT" or "trs_editor_view" in classes:
                self._capture_depth = 1
                return
            return

        self._capture_depth += 1
        if tag_lower in self._SKIP_TAGS:
            self._skip_depth += 1
        elif self._skip_depth == 0:
            if tag_lower == "br":
                self._chunks.append("\n")
            elif tag_lower in self._BLOCK_TAGS:
                self._chunks.append("\n\n")

    def handle_endtag(self, tag: str) -> None:
        if self._capture_depth == 0:
            return
        tag_lower = tag.lower()
        if tag_lower in self._SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        elif self._skip_depth == 0 and tag_lower in self._BLOCK_TAGS:
            self._chunks.append("\n\n")
        self._capture_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._capture_depth > 0 and self._skip_depth == 0:
            self._chunks.append(data)

    def render(self) -> str:
        raw = html.unescape("".join(self._chunks))
        lines = [re.sub(r"[ \t\u3000]+", " ", line).strip() for line in raw.splitlines()]
        paragraphs: list[str] = []
        for line in lines:
            if line:
                paragraphs.append(line)
        return "\n\n".join(paragraphs).strip()


def extract_gov_cn_article_markdown(
    html_text: str,
    *,
    title: str | None = None,
) -> str | None:
    """从中国政府网政策详情页提取正文 Markdown；若页面无正文返回 None。"""
    parser = _GovCnArticleParser()
    parser.feed(html_text)
    body = parser.render()
    if len(body) < 20:
        return None
    cleaned_title = (title or "").strip()
    if cleaned_title and not body.startswith(cleaned_title):
        return f"# {cleaned_title}\n\n{body}\n"
    return f"{body}\n"


def extract_gov_cn_search_payload(
    text: str,
    origin: str,
) -> tuple[list[StructuredRuleItem], int]:
    """解析中国政府网国务院政策文件库 `/search-gov/data` 返回的 JSON 列表。"""
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError("中国政府网政策库接口返回无效 JSON") from exc
    if not isinstance(payload, dict):
        raise ValueError("中国政府网政策库接口响应格式异常")
    if payload.get("code") not in (200, "200"):
        raise ValueError(f"中国政府网政策库接口返回异常状态: {payload.get('code')}")
    search_vo = payload.get("searchVO")
    if not isinstance(search_vo, dict):
        return [], 0

    base = origin.rstrip("/") + "/"
    raw_entries: list[tuple[str, str, str]] = []
    max_bucket_total = 0

    cat_map = search_vo.get("catMap")
    if isinstance(cat_map, dict) and cat_map:
        for bucket in cat_map.values():
            if not isinstance(bucket, dict):
                continue
            try:
                max_bucket_total = max(max_bucket_total, int(bucket.get("totalCount") or 0))
            except (TypeError, ValueError):
                pass
            list_vo = bucket.get("listVO")
            if isinstance(list_vo, list):
                for entry in list_vo:
                    if isinstance(entry, dict):
                        raw_url = str(entry.get("url") or "").strip()
                        if not raw_url:
                            continue
                        raw_title = str(entry.get("title") or "")
                        clean_title = html.unescape(_HTML_TAG_RE.sub("", raw_title)).strip()
                        pubtime = str(entry.get("pubtimeStr") or "")
                        raw_entries.append((pubtime, urljoin(base, raw_url), clean_title))
    else:
        try:
            max_bucket_total = max(0, int(search_vo.get("totalCount") or 0))
        except (TypeError, ValueError):
            max_bucket_total = 0
        list_vo = search_vo.get("listVO")
        if isinstance(list_vo, list):
            for entry in list_vo:
                if isinstance(entry, dict):
                    raw_url = str(entry.get("url") or "").strip()
                    if not raw_url:
                        continue
                    raw_title = str(entry.get("title") or "")
                    clean_title = html.unescape(_HTML_TAG_RE.sub("", raw_title)).strip()
                    pubtime = str(entry.get("pubtimeStr") or "")
                    raw_entries.append((pubtime, urljoin(base, raw_url), clean_title))

    raw_entries.sort(key=lambda item: item[0], reverse=True)
    items: list[StructuredRuleItem] = [
        (doc_url, clean_title, doc_url) for _pubtime, doc_url, clean_title in raw_entries
    ]
    return items, max_bucket_total


_PBC_ARTICLE_PATH_RE = re.compile(r"/tiaofasi/\d+/\d+/\d{5,}/index\.html$", re.IGNORECASE)
_PBC_NEXT_PAGE_RE = re.compile(
    r"""<a\b[^>]*?(?:tagname\s*=\s*["']([^"']+\.html)["']|onclick\s*=\s*["'][^"']*queryArticleByCondition\([^,]+,\s*['"]([^'"]+\.html)['"]\))[^>]*>\s*下一页\s*</a>""",
    re.IGNORECASE | re.DOTALL,
)
_PBC_H2_RE = re.compile(r"<h2\b[^>]*>(.*?)</h2>", re.IGNORECASE | re.DOTALL)
_PBC_TITLE_TAG_RE = re.compile(r"<title\b[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)


class _PbcArticleParser(HTMLParser):
    """提取中国人民银行条法司详情页 `#zoom` 正文容器并转为纯文本段落。"""

    _SKIP_TAGS = {"script", "style", "noscript"}
    _BLOCK_TAGS = {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self._capture_depth = 0
        self._skip_depth = 0
        self._chunks: list[str] = []
        self.pdf_links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_lower = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if self._capture_depth == 0:
            if attr_map.get("id", "").strip().lower() == "zoom":
                self._capture_depth = 1
            return
        self._capture_depth += 1
        if tag_lower in self._SKIP_TAGS:
            self._skip_depth += 1
        elif self._skip_depth == 0:
            if tag_lower == "br":
                self._chunks.append("\n")
            elif tag_lower == "a":
                href = attr_map.get("href", "").strip()
                if href and href.lower().split("?", 1)[0].endswith(".pdf"):
                    self.pdf_links.append(href)

    def handle_endtag(self, tag: str) -> None:
        if self._capture_depth == 0:
            return
        tag_lower = tag.lower()
        if tag_lower in self._SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        elif self._skip_depth == 0 and tag_lower in self._BLOCK_TAGS:
            self._chunks.append("\n\n")
        self._capture_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._capture_depth > 0 and self._skip_depth == 0:
            self._chunks.append(data)

    def render(self) -> str:
        raw = html.unescape("".join(self._chunks))
        lines = [
            re.sub(r"[ \t\u00a0\u3000]+", " ", line).strip()
            for line in raw.splitlines()
        ]
        paragraphs = [line for line in lines if line]
        return "\n\n".join(paragraphs).strip()


def extract_pbc_list_page(
    html_text: str,
    base_url: str,
) -> tuple[list[StructuredRuleItem], str | None]:
    """解析中国人民银行条法司栏目列表页，返回 (文章列表, 下一页 URL)。"""
    items: list[StructuredRuleItem] = []
    seen_urls: set[str] = set()
    for href, link_title in extract_html_links(html_text):
        abs_url = urljoin(base_url, href.strip())
        if not _PBC_ARTICLE_PATH_RE.search(abs_url):
            continue
        cleaned = html.unescape(link_title).strip()
        if not cleaned or cleaned in ("更多", "更多>>"):
            continue
        if abs_url in seen_urls:
            continue
        seen_urls.add(abs_url)
        items.append((abs_url, cleaned, base_url))

    next_url: str | None = None
    match = _PBC_NEXT_PAGE_RE.search(html_text)
    if match:
        raw_next = (match.group(1) or match.group(2) or "").strip()
        if raw_next:
            next_url = urljoin(base_url, raw_next)
    return items, next_url


def extract_pbc_zoom_pdf_links(html_text: str, base_url: str) -> list[str]:
    """提取人民银行条法司详情页 `#zoom` 容器内的 PDF 附件链接（用于早期纯附件页兜底）。"""
    parser = _PbcArticleParser()
    parser.feed(html_text)
    seen: set[str] = set()
    urls: list[str] = []
    for href in parser.pdf_links:
        abs_url = urljoin(base_url, href)
        if abs_url not in seen:
            seen.add(abs_url)
            urls.append(abs_url)
    return urls


def extract_pbc_article_markdown(
    html_text: str,
    *,
    title: str | None = None,
) -> tuple[str | None, str | None]:
    """从人民银行条法司详情页提取完整标题与正文 Markdown；无正文或仅含短附件名返回 (title, None)。"""
    parser = _PbcArticleParser()
    parser.feed(html_text)
    body = parser.render()

    resolved_title = (title or "").strip()
    h2_match = _PBC_H2_RE.search(html_text)
    if h2_match:
        candidate = html.unescape(_HTML_TAG_RE.sub("", h2_match.group(1))).strip()
        if candidate:
            resolved_title = candidate
    if not resolved_title:
        t_match = _PBC_TITLE_TAG_RE.search(html_text)
        if t_match:
            resolved_title = html.unescape(_HTML_TAG_RE.sub("", t_match.group(1))).strip()

    if len(body) < 20 or (len(body) < 150 and parser.pdf_links):
        return resolved_title or None, None

    if resolved_title and not body.startswith(resolved_title):
        md = f"# {resolved_title}\n\n{body}\n"
    else:
        md = f"{body}\n"
    return resolved_title or None, md


_SAFE_ARTICLE_PATH_RE = re.compile(r"/safe/\d{4}/\d{4}/\d+\.html$", re.IGNORECASE)
_SAFE_NEXT_PAGE_RE = re.compile(
    r"""<a\b[^>]*?href\s*=\s*["']([^"']+\.html)["'][^>]*>\s*下一页\s*</a>""",
    re.IGNORECASE | re.DOTALL,
)
_SAFE_TITLE_TAG_RE = re.compile(r"<title\b[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)


class _SafeArticleParser(HTMLParser):
    """提取国家外汇管理局详情页 `#content` 正文容器并转为纯文本段落。"""

    _SKIP_TAGS = {"script", "style", "noscript"}
    _BLOCK_TAGS = {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self._capture_depth = 0
        self._skip_depth = 0
        self._chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_lower = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if self._capture_depth == 0:
            if attr_map.get("id", "").strip().lower() == "content":
                self._capture_depth = 1
            return
        self._capture_depth += 1
        if tag_lower in self._SKIP_TAGS:
            self._skip_depth += 1
        elif self._skip_depth == 0 and tag_lower == "br":
            self._chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if self._capture_depth == 0:
            return
        tag_lower = tag.lower()
        if tag_lower in self._SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        elif self._skip_depth == 0 and tag_lower in self._BLOCK_TAGS:
            self._chunks.append("\n\n")
        self._capture_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._capture_depth > 0 and self._skip_depth == 0:
            self._chunks.append(data)

    def render(self) -> str:
        raw = html.unescape("".join(self._chunks))
        lines = [
            re.sub(r"[ \t\u00a0\u200b\u3000]+", " ", line).strip()
            for line in raw.splitlines()
        ]
        paragraphs = [line for line in lines if line]
        return "\n\n".join(paragraphs).strip()


def extract_safe_list_page(
    html_text: str,
    base_url: str,
) -> tuple[list[StructuredRuleItem], str | None]:
    """解析国家外汇管理局政策法规栏目列表页，返回 (文章列表, 下一页 URL)。"""
    items: list[StructuredRuleItem] = []
    seen_urls: set[str] = set()
    for href, link_title in extract_html_links(html_text):
        abs_url = urljoin(base_url, href.strip())
        if not _SAFE_ARTICLE_PATH_RE.search(abs_url):
            continue
        cleaned = html.unescape(link_title).replace("\u200b", "").strip()
        if not cleaned:
            continue
        if abs_url in seen_urls:
            continue
        seen_urls.add(abs_url)
        items.append((abs_url, cleaned, base_url))

    next_url: str | None = None
    match = _SAFE_NEXT_PAGE_RE.search(html_text)
    if match:
        raw_next = match.group(1).strip()
        if raw_next:
            next_url = urljoin(base_url, raw_next)
    return items, next_url


def extract_safe_article_markdown(
    html_text: str,
    *,
    title: str | None = None,
) -> tuple[str | None, str | None]:
    """从国家外汇管理局详情页提取完整标题与正文 Markdown；无正文返回 (None, None)。"""
    parser = _SafeArticleParser()
    parser.feed(html_text)
    body = parser.render()
    if len(body) < 20:
        return None, None

    resolved_title = (title or "").replace("\u200b", "").strip()
    t_match = _SAFE_TITLE_TAG_RE.search(html_text)
    if t_match:
        raw_t = html.unescape(_HTML_TAG_RE.sub("", t_match.group(1))).replace("\u200b", "").strip()
        # 去掉末尾的 "_栏目名_国家外汇管理局门户网站"
        if "_" in raw_t:
            raw_t = raw_t.split("_", 1)[0].strip()
        if raw_t:
            resolved_title = raw_t

    if resolved_title and not body.startswith(resolved_title):
        md = f"# {resolved_title}\n\n{body}\n"
    else:
        md = f"{body}\n"
    return resolved_title or None, md


def extract_flk_search_payload(
    text: str,
    origin: str,
) -> tuple[list[StructuredRuleItem], int]:
    """解析国家法律法规数据库 `/law-search/search/list` 返回的 JSON 列表。"""
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError("国家法律法规数据库检索接口返回无效 JSON") from exc
    if not isinstance(payload, dict):
        raise ValueError("国家法律法规数据库检索接口响应格式异常")
    raw_total = payload.get("total", 0)
    try:
        total = max(0, int(raw_total))
    except (TypeError, ValueError):
        total = 0
    rows = payload.get("rows")
    if not isinstance(rows, list):
        return [], total

    base = origin.rstrip("/")
    items: list[StructuredRuleItem] = []
    for entry in rows:
        if not isinstance(entry, dict):
            continue
        bbbs = str(entry.get("bbbs") or "").strip()
        if not bbbs:
            continue
        raw_title = str(entry.get("title") or "")
        title = html.unescape(_HTML_TAG_RE.sub("", raw_title)).strip()
        download_meta_url = (
            f"{base}/law-search/download/pc?format=pdf&bbbs={quote(bbbs, safe='')}"
        )
        detail_url = f"{base}/detail?bbbs={quote(bbbs, safe='')}"
        items.append((download_meta_url, title, detail_url))
    return items, total


def extract_flk_download_url(text: str) -> str | None:
    """解析国家法律法规数据库 `/law-search/download/pc` 返回的公网签名 PDF URL。"""
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError("国家法律法规数据库下载接口返回无效 JSON") from exc
    if not isinstance(payload, dict):
        raise ValueError("国家法律法规数据库下载接口响应格式异常")
    code = payload.get("code")
    if code not in (200, "200", None):
        raise ValueError(f"国家法律法规数据库下载接口返回异常状态: {code}")
    data = payload.get("data")
    if not isinstance(data, dict):
        return None
    url = str(data.get("url") or "").strip()
    return url or None


ADAPTER_EXTRACTORS: dict[str, AdapterExtractor] = {
    "generic": extract_html_links,
    "szse": lambda text: extract_html_links(text) + extract_szse_links(text),
    "nfra": extract_html_links,
    "csrc": extract_html_links,
    "gov_cn": extract_html_links,
    "pbc": extract_html_links,
    "safe": extract_html_links,
    "flk": extract_html_links,
}


def extract_links(adapter: str, text: str) -> list[ExtractedLink]:
    extractor = ADAPTER_EXTRACTORS.get(adapter)
    if extractor is None:
        raise ValueError(f"不支持的爬虫适配器: {adapter}")
    return extractor(text)
