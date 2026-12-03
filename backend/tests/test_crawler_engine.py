"""内置爬虫引擎单元测试：URL 规范化、白名单、SSRF 内网拦截、适配器提取与 PDF 校验。"""

from __future__ import annotations

import pytest

from app.crawler import (
    CrawlConfig,
    FetchResult,
    check_url,
    crawl_source,
    extract_links,
    normalize_url,
    validate_host_ssrf,
)

SAMPLE_PDF = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF\n"


class _FakeFetcher:
    def __init__(self, responses: dict[str, FetchResult | Exception]) -> None:
        self._responses = responses
        self.calls: list[str] = []

    def get(self, url: str, *, robots: bool = True) -> FetchResult:
        self.calls.append(url)
        item = self._responses[url]
        if isinstance(item, Exception):
            raise item
        return item


def test_normalize_url_and_rejects_bad_schemes_or_credentials():
    assert (
        normalize_url("HTTPS://Investor.SZSE.cn:443/lawrules/index.html#sec1")
        == "https://investor.szse.cn/lawrules/index.html"
    )
    assert (
        normalize_url("http://example.com:80/a.pdf?v=1")
        == "http://example.com/a.pdf?v=1"
    )
    with pytest.raises(ValueError, match="http/https"):
        normalize_url("file:///etc/passwd")
    with pytest.raises(ValueError, match="凭据"):
        normalize_url("https://user:pass@example.com/a.pdf")


def test_ssrf_blocks_private_loopback_and_link_local_ips():
    with pytest.raises(ValueError, match="内网"):
        validate_host_ssrf("127.0.0.1")
    with pytest.raises(ValueError, match="内网"):
        validate_host_ssrf("169.254.169.254")
    with pytest.raises(ValueError, match="内网"):
        validate_host_ssrf("10.0.0.5")
    with pytest.raises(ValueError, match="内网"):
        validate_host_ssrf(
            "internal.example.com", resolver=lambda _host: ["192.168.1.10"]
        )
    # 公网 IP 通过校验
    validate_host_ssrf("public.example.com", resolver=lambda _host: ["93.184.216.34"])
    # 测试开关允许内网
    validate_host_ssrf("127.0.0.1", allow_private_ips=True)


def test_check_url_enforces_allowed_hosts():
    url = check_url(
        "https://investor.szse.cn/lawrules/rules/regu/index.html",
        ["investor.szse.cn"],
        resolver=lambda _h: ["120.24.1.1"],
    )
    assert url == "https://investor.szse.cn/lawrules/rules/regu/index.html"
    with pytest.raises(ValueError, match="白名单"):
        check_url(
            "https://evil.example.com/a.pdf",
            ["investor.szse.cn"],
            resolver=lambda _h: ["93.184.216.34"],
        )


def test_szse_and_generic_adapters_extract_links():
    html_text = """
    <html><body>
      <a href="/docs/rule1.pdf">规则一</a>
      <script>
        // var curHref = 'https://ignored.example/x.pdf';
        var curHref = './2025/rule2.pdf';
        var curTitle = '深交所&amp;规则二';
      </script>
    </body></html>
    """
    generic = extract_links("generic", html_text)
    assert generic == [("/docs/rule1.pdf", "规则一")]
    szse = extract_links("szse", html_text)
    assert ("/docs/rule1.pdf", "规则一") in szse
    assert ("./2025/rule2.pdf", "深交所&规则二") in szse


def test_crawl_source_discovers_pdfs_and_isolates_invalid_files():
    seed = "https://investor.szse.cn/lawrules/rules/regu/index.html"
    good_pdf = "https://investor.szse.cn/lawrules/rules/regu/a.pdf"
    bad_pdf = "https://investor.szse.cn/lawrules/rules/regu/broken.pdf"
    page_html = f"""
    <html><body>
      <script>
        var curHref = './a.pdf';
        var curTitle = '证券法实施办法';
      </script>
      <a href="{bad_pdf}">损坏文件</a>
      <a href="https://outside.example.com/other.pdf">站外链接</a>
    </body></html>
    """.encode()

    fetcher = _FakeFetcher(
        {
            seed: FetchResult(
                body=page_html,
                final_url=seed,
                headers={"Content-Type": "text/html; charset=utf-8"},
                encoding="utf-8",
            ),
            good_pdf: FetchResult(
                body=SAMPLE_PDF,
                final_url=good_pdf,
                headers={"Content-Type": "application/pdf"},
                encoding="utf-8",
            ),
            bad_pdf: FetchResult(
                body=b"%PDF-1.4\ntruncated without eof",
                final_url=bad_pdf,
                headers={"Content-Type": "application/pdf"},
                encoding="utf-8",
            ),
        }
    )
    config = CrawlConfig(
        adapter="szse",
        allowed_hosts=("investor.szse.cn",),
        seeds=(seed,),
        link_pattern=r"\.pdf($|\?)",
        max_depth=1,
        max_tasks=10,
        interval_seconds=0,
        allow_private_ips=True,
    )
    outcome = crawl_source(config, fetcher=fetcher)
    assert len(outcome.documents) == 1
    assert outcome.documents[0].download_url == good_pdf
    assert outcome.documents[0].title == "证券法实施办法"
    assert outcome.documents[0].source_page_url == seed
    assert len(outcome.failures) == 1
    assert outcome.failures[0].url == bad_pdf
    assert "结束标记" in outcome.failures[0].error
