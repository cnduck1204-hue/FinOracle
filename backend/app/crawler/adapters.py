"""提取已下载网页中的站点链接（纯文本解析，不执行网页脚本）。"""

from __future__ import annotations

import html
import re
from collections.abc import Callable
from html.parser import HTMLParser

ExtractedLink = tuple[str, str]
AdapterExtractor = Callable[[str], list[ExtractedLink]]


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


ADAPTER_EXTRACTORS: dict[str, AdapterExtractor] = {
    "generic": extract_html_links,
    "szse": lambda text: extract_html_links(text) + extract_szse_links(text),
}


def extract_links(adapter: str, text: str) -> list[ExtractedLink]:
    extractor = ADAPTER_EXTRACTORS.get(adapter)
    if extractor is None:
        raise ValueError(f"不支持的爬虫适配器: {adapter}")
    return extractor(text)
