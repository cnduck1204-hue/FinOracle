"""内置爬虫引擎单元测试：URL 规范化、白名单、SSRF 内网拦截、适配器提取与 PDF 校验。"""

from __future__ import annotations

import json

import pytest

from app.crawler import (
    CrawlConfig,
    FetchResult,
    check_url,
    crawl_source,
    extract_csrc_channel_id,
    extract_csrc_search_payload,
    extract_gov_cn_article_markdown,
    extract_gov_cn_search_payload,
    extract_links,
    extract_nfra_rules_payload,
    extract_pbc_article_markdown,
    extract_pbc_list_page,
    extract_safe_article_markdown,
    extract_safe_list_page,
    normalize_url,
    validate_host_ssrf,
)

SAMPLE_PDF = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF\n"


class _FakeFetcher:
    def __init__(
        self,
        responses: dict[str, FetchResult | Exception],
        post_responses: dict[tuple[str, str], FetchResult | Exception] | None = None,
    ) -> None:
        self._responses = responses
        self._post_responses = post_responses or {}
        self.calls: list[str] = []
        self.post_calls: list[tuple[str, dict[str, object]]] = []

    def get(self, url: str, *, robots: bool = True) -> FetchResult:
        self.calls.append(url)
        item = self._responses[url]
        if isinstance(item, Exception):
            raise item
        return item

    def post_json(
        self,
        url: str,
        payload: dict[str, object],
        *,
        robots: bool = True,
    ) -> FetchResult:
        self.post_calls.append((url, payload))
        page_no = str(payload.get("pageNo", "1"))
        item = self._post_responses[(url, page_no)]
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
    assert outcome.documents[0].source_page_url == good_pdf
    assert len(outcome.failures) == 1
    assert outcome.failures[0].url == bad_pdf
    assert "结束标记" in outcome.failures[0].error


def test_nfra_adapter_extracts_payload_and_paginates_with_task_limit():
    seed = "https://www.nfra.gov.cn/cn/view/pages/zhengwuxinxi/guizhang.html"
    api_url = "https://www.nfra.gov.cn/cbircweb/solr/solrRulesSearch"
    pdf1 = "https://www.nfra.gov.cn/cbircweb/download/downloadguizPdf?docId=1277241"
    pdf2 = "https://www.nfra.gov.cn/cbircweb/download/downloadguizPdf?docId=1268952"

    page1_json = """
    {
      "rptCode": 200,
      "data": {
        "total": 20,
        "lists": [
          {"docId": "1277241", "itemId": "4214", "docTitle": "<b>资产管理信托管理办法</b>"},
          {"docId": "1268952", "itemId": "4214", "docTitle": "保险公司资产负债管理办法"}
        ]
      }
    }
    """
    items, total = extract_nfra_rules_payload(page1_json, "https://www.nfra.gov.cn")
    assert total == 20
    assert items == [
        (
            pdf1,
            "资产管理信托管理办法",
            "https://www.nfra.gov.cn/nfra/#/cn/rulesDetail/1277241",
        ),
        (
            pdf2,
            "保险公司资产负债管理办法",
            "https://www.nfra.gov.cn/nfra/#/cn/rulesDetail/1268952",
        ),
    ]

    page2_json = """
    {
      "rptCode": 200,
      "data": {
        "total": 20,
        "lists": [
          {"docId": "1264238", "itemId": "4214", "docTitle": "第三条规章"}
        ]
      }
    }
    """
    fetcher = _FakeFetcher(
        responses={
            seed: FetchResult(
                body=b"<html><body><div ng-app='myApp'></div></body></html>",
                final_url=seed,
                headers={"Content-Type": "text/html; charset=utf-8"},
                encoding="utf-8",
            ),
            pdf1: FetchResult(
                body=SAMPLE_PDF,
                final_url=pdf1,
                headers={"Content-Type": "application/pdf"},
                encoding="utf-8",
            ),
            pdf2: FetchResult(
                body=SAMPLE_PDF,
                final_url=pdf2,
                headers={"Content-Type": "application/pdf"},
                encoding="utf-8",
            ),
        },
        post_responses={
            (api_url, "1"): FetchResult(
                body=page1_json.encode("utf-8"),
                final_url=api_url,
                headers={"Content-Type": "application/json; charset=utf-8"},
                encoding="utf-8",
            ),
            (api_url, "2"): FetchResult(
                body=page2_json.encode("utf-8"),
                final_url=api_url,
                headers={"Content-Type": "application/json; charset=utf-8"},
                encoding="utf-8",
            ),
        },
    )
    config = CrawlConfig(
        adapter="nfra",
        allowed_hosts=("www.nfra.gov.cn",),
        seeds=(seed,),
        link_pattern=r"^https://www\.nfra\.gov\.cn/cbircweb/download/downloadguizPdf\?docId=",
        max_depth=1,
        max_tasks=3,
        interval_seconds=0,
        allow_private_ips=True,
    )
    outcome = crawl_source(config, fetcher=fetcher)
    assert len(outcome.failures) == 0
    assert [doc.download_url for doc in outcome.documents] == [pdf1, pdf2]
    assert [doc.title for doc in outcome.documents] == [
        "资产管理信托管理办法",
        "保险公司资产负债管理办法",
    ]
    assert (
        outcome.documents[0].source_page_url
        == "https://www.nfra.gov.cn/nfra/#/cn/rulesDetail/1277241"
    )
    # 达到 max_tasks=3（1 个种子 + 2 个 PDF）后不再请求第 2 页
    assert len(fetcher.post_calls) == 1


def test_csrc_adapter_extracts_channel_and_pdfs():
    seed = "https://www.csrc.gov.cn/csrc/c100033/zfxxgk_zdgk.shtml"
    policy_menu_url = "https://www.csrc.gov.cn/getChannelList?channelCode=c106255"
    policy_channel_id = "d5c69b3f67334ed984a43e864f42f1ab"
    api_page1 = (
        f"https://www.csrc.gov.cn/searchList/{policy_channel_id}"
        "?_isAgg=true&_isJson=true&_pageSize=20&_template=index&_rangeTimeGte=&_channelName=&page=1"
    )
    pdf1 = "https://www.csrc.gov.cn/csrc/c106256/c3217074/3217074/files/rule.pdf"
    page_html = (
        '<head><meta name="channelid" content="9acdd0a7dc4d4cfd8a758e78f0d3bb31"></head>'
        '<body><input id="channelid" type="hidden" value="8d1c236a98924e38a854bbb9f215efb9"></body>'
    )
    assert extract_csrc_channel_id(page_html) == "8d1c236a98924e38a854bbb9f215efb9"
    assert (
        extract_csrc_channel_id(
            '<meta name="channelid" content="d5c69b3f67334ed984a43e864f42f1ab">'
        )
        == policy_channel_id
    )
    menu_json = f"""
    {{
      "code": 200,
      "results": {{
        "channelId": "54e6896490a240079b56d7a7825fba6f",
        "children": [
          {{"channelId": "{policy_channel_id}", "channelName": "规章"}}
        ]
      }}
    }}
    """

    api_json = """
    {
      "data": {
        "total": 2,
        "results": [
          {
            "title": "非PDF表格通知",
            "url": "//www.csrc.gov.cn/csrc/c106251/c1/content.shtml",
            "resList": [
              {"filePath": "/csrc/c106251/c1/files/a.xlsx", "title": "a.xlsx"}
            ]
          },
          {
            "title": "中国证监会派出机构监管职责规定",
            "url": "//www.csrc.gov.cn/csrc/c106256/c3217074/content.shtml",
            "resList": [
              {"filePath": "/csrc/c106256/c3217074/3217074/files/rule.pdf", "title": "附件.pdf"}
            ]
          }
        ]
      }
    }
    """
    items, total = extract_csrc_search_payload(api_json, "https://www.csrc.gov.cn")
    assert total == 2
    assert items == [
        (
            pdf1,
            "中国证监会派出机构监管职责规定",
            "https://www.csrc.gov.cn/csrc/c106256/c3217074/content.shtml",
        )
    ]

    fetcher = _FakeFetcher(
        responses={
            seed: FetchResult(
                body=page_html.encode("utf-8"),
                final_url=seed,
                headers={"Content-Type": "text/html; charset=utf-8"},
                encoding="utf-8",
            ),
            policy_menu_url: FetchResult(
                body=menu_json.encode("utf-8"),
                final_url=policy_menu_url,
                headers={"Content-Type": "application/json; charset=utf-8"},
                encoding="utf-8",
            ),
            api_page1: FetchResult(
                body=api_json.encode("utf-8"),
                final_url=api_page1,
                headers={"Content-Type": "application/json; charset=utf-8"},
                encoding="utf-8",
            ),
            pdf1: FetchResult(
                body=SAMPLE_PDF,
                final_url=pdf1,
                headers={"Content-Type": "application/pdf"},
                encoding="utf-8",
            ),
        }
    )
    config = CrawlConfig(
        adapter="csrc",
        allowed_hosts=("www.csrc.gov.cn",),
        seeds=(seed,),
        link_pattern=r"^https://www\.csrc\.gov\.cn/csrc/.*\.pdf(?:\?|$)",
        max_depth=1,
        max_tasks=10,
        interval_seconds=0,
        allow_private_ips=True,
    )
    outcome = crawl_source(config, fetcher=fetcher)
    assert len(outcome.failures) == 0
    assert [doc.download_url for doc in outcome.documents] == [pdf1]
    assert outcome.documents[0].title == "中国证监会派出机构监管职责规定"
    assert (
        outcome.documents[0].source_page_url
        == "https://www.csrc.gov.cn/csrc/c106256/c3217074/content.shtml"
    )


def test_gov_cn_adapter_splits_multi_categories_and_extracts_markdown():
    seed_1080 = "https://sousuo.www.gov.cn/zcwjk/policyDocumentLibrary?q=&t=zhengcelibrary_gw_bm&childtype=1080"
    seed_1081 = "https://sousuo.www.gov.cn/zcwjk/policyDocumentLibrary?q=&t=zhengcelibrary_gw_bm&childtype=1081"
    api_1080 = "https://sousuo.www.gov.cn/search-gov/data?t=zhengcelibrary_gw_bm&q=&sort=pubtime&sortType=1&n=20&childtype=1080&p=1"
    api_1081 = "https://sousuo.www.gov.cn/search-gov/data?t=zhengcelibrary_gw_bm&q=&sort=pubtime&sortType=1&n=20&childtype=1081&p=1"
    doc_1080 = "https://www.gov.cn/zhengce/zhengceku/202606/content_7072482.htm"
    doc_1081 = "https://www.gov.cn/zhengce/zhengceku/202609/content_7081973.htm"

    json_1080 = f"""
    {{
      "code": 200,
      "searchVO": {{
        "catMap": {{
          "gongwen": {{
            "totalCount": 2,
            "listVO": [
              {{"title": "国民经济规划通知", "url": "{doc_1080}", "pubtimeStr": "2026.06.17"}},
              {{"title": "第二条经济政策", "url": "https://www.gov.cn/zhengce/zhengceku/202605/content_2.htm", "pubtimeStr": "2026.05.01"}}
            ]
          }}
        }}
      }}
    }}
    """
    json_1081 = f"""
    {{
      "code": 200,
      "searchVO": {{
        "catMap": {{
          "gongwen": {{
            "totalCount": 1,
            "listVO": [
              {{"title": "中华人民共和国审计法实施条例", "url": "{doc_1081}", "pubtimeStr": "2026.09.24"}}
            ]
          }}
        }}
      }}
    }}
    """
    items, total = extract_gov_cn_search_payload(json_1081, "https://sousuo.www.gov.cn")
    assert total == 1
    assert items == [(doc_1081, "中华人民共和国审计法实施条例", doc_1081)]

    article_html = """
    <html><body>
      <div class="nav">导航栏不应提取</div>
      <div class="b12c pages_content" id="UCAP-CONTENT">
        <p>第一条 根据《中华人民共和国审计法》，制定本条例。</p>
        <p>第二条 审计机关依法独立行使审计监督权。</p>
        <script>console.log("ignore");</script>
      </div>
    </body></html>
    """
    md = extract_gov_cn_article_markdown(article_html, title="中华人民共和国审计法实施条例")
    assert md is not None
    assert md.startswith("# 中华人民共和国审计法实施条例\n\n")
    assert "第一条 根据《中华人民共和国审计法》，制定本条例。" in md
    assert "导航栏不应提取" not in md
    assert "console.log" not in md

    fetcher = _FakeFetcher(
        responses={
            seed_1080: FetchResult(
                body=b"<html><body><div id='app'></div></body></html>",
                final_url=seed_1080,
                headers={"Content-Type": "text/html; charset=utf-8"},
                encoding="utf-8",
            ),
            seed_1081: FetchResult(
                body=b"<html><body><div id='app'></div></body></html>",
                final_url=seed_1081,
                headers={"Content-Type": "text/html; charset=utf-8"},
                encoding="utf-8",
            ),
            api_1080: FetchResult(
                body=json_1080.encode("utf-8"),
                final_url=api_1080,
                headers={"Content-Type": "application/json; charset=utf-8"},
                encoding="utf-8",
            ),
            api_1081: FetchResult(
                body=json_1081.encode("utf-8"),
                final_url=api_1081,
                headers={"Content-Type": "application/json; charset=utf-8"},
                encoding="utf-8",
            ),
            doc_1080: FetchResult(
                body=article_html.encode("utf-8"),
                final_url=doc_1080,
                headers={"Content-Type": "text/html; charset=utf-8"},
                encoding="utf-8",
            ),
            doc_1081: FetchResult(
                body=article_html.encode("utf-8"),
                final_url=doc_1081,
                headers={"Content-Type": "text/html; charset=utf-8"},
                encoding="utf-8",
            ),
        }
    )
    config = CrawlConfig(
        adapter="gov_cn",
        allowed_hosts=("sousuo.www.gov.cn", "www.gov.cn"),
        seeds=(seed_1080, seed_1081),
        link_pattern=r"^https://www\.gov\.cn/zhengce/.*(?:\.htm|\.pdf)(?:\?|$)",
        max_depth=1,
        max_tasks=4,
        interval_seconds=0,
        allow_private_ips=True,
    )
    outcome = crawl_source(config, fetcher=fetcher)
    assert len(outcome.failures) == 0
    assert [doc.download_url for doc in outcome.documents] == [doc_1080, doc_1081]
    assert [doc.file_type for doc in outcome.documents] == ["md", "md"]
    assert [doc.title for doc in outcome.documents] == [
        "国民经济规划通知",
        "中华人民共和国审计法实施条例",
    ]


def test_title_include_and_exclude_patterns_filter_non_regulations():
    seed = "https://www.gov.cn/list.html"
    keep_url = "https://www.gov.cn/a.pdf"
    keep_print_url = "https://www.gov.cn/b.pdf"
    drop_notice_url = "https://www.gov.cn/c.pdf"
    drop_reply_url = "https://www.gov.cn/d.pdf"
    html_page = f"""
    <html><body>
      <a href="{keep_url}">中华人民共和国审计法实施条例</a>
      <a href="{keep_print_url}">关于印发《中央预算内投资计划管理办法》的通知</a>
      <a href="{drop_notice_url}">关于优化离境退税服务推动政策规范落实的通知</a>
      <a href="{drop_reply_url}">关于开发区升级规定的批复</a>
    </body></html>
    """.encode()

    fetcher = _FakeFetcher(
        responses={
            seed: FetchResult(
                body=html_page,
                final_url=seed,
                headers={"Content-Type": "text/html; charset=utf-8"},
                encoding="utf-8",
            ),
            keep_url: FetchResult(
                body=SAMPLE_PDF,
                final_url=keep_url,
                headers={"Content-Type": "application/pdf"},
                encoding="utf-8",
            ),
            keep_print_url: FetchResult(
                body=SAMPLE_PDF,
                final_url=keep_print_url,
                headers={"Content-Type": "application/pdf"},
                encoding="utf-8",
            ),
        }
    )
    config = CrawlConfig(
        adapter="generic",
        allowed_hosts=("www.gov.cn",),
        seeds=(seed,),
        link_pattern=r"\.pdf$",
        title_include_pattern=r"(?:条例|办法|规定|规则|细则|准则|指引|指南|规范|章程)",
        title_exclude_pattern=r"(?:(?<!》)的通知$|批复|复函|名单|抽样调查)",
        max_depth=1,
        max_tasks=10,
        interval_seconds=0,
        allow_private_ips=True,
    )
    outcome = crawl_source(config, fetcher=fetcher)
    assert len(outcome.failures) == 0
    assert [doc.download_url for doc in outcome.documents] == [keep_url, keep_print_url]


def test_pbc_adapter_paginates_skips_and_extracts_markdown():
    seed = "http://www.pbc.gov.cn/tiaofasi/144941/144957/index.html"
    page2 = "http://www.pbc.gov.cn/tiaofasi/144941/144957/21892-2.html"
    art1 = "http://www.pbc.gov.cn/tiaofasi/144941/144957/2026112716494015022/index.html"
    art2 = "http://www.pbc.gov.cn/tiaofasi/144941/144957/5414094/index.html"

    page1_html = """
    <html><body>
      <a href="/tiaofasi/144941/144957/2026112716494015022/index.html">中国人民银行令〔2026〕第5号（人民币存贷款利率管理规定）</a>
      <a style="cursor:pointer" tagname="/tiaofasi/144941/144957/21892-2.html" class="pagingNormal">下一页</a>
    </body></html>
    """
    page2_html = """
    <html><body>
      <a href="/tiaofasi/144941/144957/5414094/index.html">中国人民银行令〔2024〕第4号（非银行支付机构监督管理条例实施...</a>
    </body></html>
    """
    art2_html = """
    <html>
      <head><title>中国人民银行令〔2024〕第4号（非银行支付机构监督管理条例实施细则）</title></head>
      <body>
        <h2>中国人民银行令〔2024〕第4号（非银行支付机构监督管理条例实施细则）</h2>
        <div id="zoom">
          <p>第一章 总则</p>
          <p>第一条 为了规范非银行支付机构监督管理，根据有关法律法规制定本细则。</p>
        </div>
      </body>
    </html>
    """

    items1, next_url = extract_pbc_list_page(page1_html, seed)
    assert len(items1) == 1
    assert items1[0][0] == art1
    assert next_url == page2

    full_title, md = extract_pbc_article_markdown(art2_html, title="截断标题...")
    assert full_title == "中国人民银行令〔2024〕第4号（非银行支付机构监督管理条例实施细则）"
    assert md is not None and "第一条 为了规范非银行支付机构监督管理" in md

    fetcher = _FakeFetcher(
        responses={
            seed: FetchResult(
                body=page1_html.encode("utf-8"),
                final_url=seed,
                headers={"Content-Type": "text/html; charset=utf-8"},
                encoding="utf-8",
            ),
            page2: FetchResult(
                body=page2_html.encode("utf-8"),
                final_url=page2,
                headers={"Content-Type": "text/html; charset=utf-8"},
                encoding="utf-8",
            ),
            art2: FetchResult(
                body=art2_html.encode("utf-8"),
                final_url=art2,
                headers={"Content-Type": "text/html; charset=utf-8"},
                encoding="utf-8",
            ),
        }
    )
    config = CrawlConfig(
        adapter="pbc",
        allowed_hosts=("www.pbc.gov.cn",),
        seeds=(seed,),
        link_pattern=r"^https?://www\.pbc\.gov\.cn/tiaofasi/144941/\d+/\d+/index\.html$",
        max_depth=1,
        max_tasks=2,  # 1 种子 + 1 篇新规章
        interval_seconds=0,
        allow_private_ips=True,
    )
    # 模拟 art1 已入库，跳过 art1 后自动翻到第 2 页抓 art2 并还原完整标题
    outcome = crawl_source(
        config,
        fetcher=fetcher,
        should_skip=lambda url, _title: url == art1,
    )
    assert len(outcome.failures) == 0
    assert outcome.skipped_existing == 1
    assert len(outcome.documents) == 1
    assert outcome.documents[0].download_url == art2
    assert outcome.documents[0].file_type == "md"
    assert (
        outcome.documents[0].title
        == "中国人民银行令〔2024〕第4号（非银行支付机构监督管理条例实施细则）"
    )
    assert art1 not in fetcher.calls


def test_safe_adapter_paginates_skips_and_extracts_markdown():
    seed = "https://www.safe.gov.cn/safe/zcfg/index.html"
    page2 = "https://www.safe.gov.cn/safe/zcfg/index_2.html"
    art1 = "https://www.safe.gov.cn/safe/2026/0929/27935.html"
    art2 = "https://www.safe.gov.cn/safe/2024/1227/25585.html"

    page1_html = """
    <html><body>
      <a href="/safe/2026/0929/27935.html">外汇领域行刑反向衔接工作指引</a>
      <a href="/safe/zcfg/index_2.html" title="下一页">下一页</a>
    </body></html>
    """
    page2_html = """
    <html><body>
      <a href="/safe/2024/1227/25585.html">国家外汇管理局关于印发《银行外汇风险交易报告管理办法（试行）...</a>
    </body></html>
    """
    art2_html = """
    <html>
      <head><title>国家外汇管理局关于印发《银行外汇风险交易报告管理办法（试行）》的通知_政策法规_国家外汇管理局门户网站</title></head>
      <body>
        <div id="content" class="detail_content">
          <p>第一条 为加强银行外汇风险交易管理，防范跨境资金流动风险，制定本办法。</p>
          <p>第二条 银行应当建立健全外汇风险交易监测与报告机制。</p>
        </div>
      </body>
    </html>
    """

    items1, next_url = extract_safe_list_page(page1_html, seed)
    assert len(items1) == 1
    assert items1[0][0] == art1
    assert next_url == page2

    full_title, md = extract_safe_article_markdown(art2_html, title="截断标题...")
    assert full_title == "国家外汇管理局关于印发《银行外汇风险交易报告管理办法（试行）》的通知"
    assert md is not None and "第一条 为加强银行外汇风险交易管理" in md

    fetcher = _FakeFetcher(
        responses={
            seed: FetchResult(
                body=page1_html.encode("utf-8"),
                final_url=seed,
                headers={"Content-Type": "text/html; charset=utf-8"},
                encoding="utf-8",
            ),
            page2: FetchResult(
                body=page2_html.encode("utf-8"),
                final_url=page2,
                headers={"Content-Type": "text/html; charset=utf-8"},
                encoding="utf-8",
            ),
            art2: FetchResult(
                body=art2_html.encode("utf-8"),
                final_url=art2,
                headers={"Content-Type": "text/html; charset=utf-8"},
                encoding="utf-8",
            ),
        }
    )
    config = CrawlConfig(
        adapter="safe",
        allowed_hosts=("www.safe.gov.cn",),
        seeds=(seed,),
        link_pattern=r"^https://www\.safe\.gov\.cn/safe/\d{4}/\d{4}/\d+\.html$",
        max_depth=1,
        max_tasks=2,
        interval_seconds=0,
        allow_private_ips=True,
    )
    outcome = crawl_source(
        config,
        fetcher=fetcher,
        should_skip=lambda url, _title: url == art1,
    )
    assert len(outcome.failures) == 0
    assert outcome.skipped_existing == 1
    assert len(outcome.documents) == 1
    assert outcome.documents[0].download_url == art2
    assert outcome.documents[0].file_type == "md"
    assert (
        outcome.documents[0].title
        == "国家外汇管理局关于印发《银行外汇风险交易报告管理办法（试行）》的通知"
    )
    assert art1 not in fetcher.calls


def test_nfra_adapter_supports_normative_docinfo_itemid() -> None:
    """NFRA 种子含 itemId 参数时应走 DocInfo/SelectDocByItemIdAndChild 并下载 downloadPdf。"""
    seed = "https://www.nfra.gov.cn/cn/view/pages/ItemList.html?itemPId=923&itemId=928"
    api_url = (
        "https://www.nfra.gov.cn/cbircweb/DocInfo/SelectDocByItemIdAndChild"
        "?itemId=928&pageSize=15&pageIndex=1"
    )
    pdf_url = "https://www.nfra.gov.cn/cbircweb/download/downloadPdf?docId=1279049"
    api_payload = {
        "rptCode": 200,
        "data": {
            "total": 1,
            "rows": [
                {
                    "docId": 1279049,
                    "itemId": 928,
                    "docSubtitle": "国家金融监督管理总局办公厅关于加强财产保险公司费用分摊管理工作的通知",
                }
            ],
        },
    }
    fetcher = _FakeFetcher(
        responses={
            seed: FetchResult(
                body=b"<html><body>normative list</body></html>",
                final_url=seed,
                headers={"Content-Type": "text/html; charset=utf-8"},
                encoding="utf-8",
            ),
            api_url: FetchResult(
                body=json.dumps(api_payload).encode("utf-8"),
                final_url=api_url,
                headers={"Content-Type": "application/json; charset=utf-8"},
                encoding="utf-8",
            ),
            pdf_url: FetchResult(
                body=SAMPLE_PDF,
                final_url=pdf_url,
                headers={"Content-Type": "application/pdf"},
                encoding="utf-8",
            ),
        }
    )
    config = CrawlConfig(
        adapter="nfra",
        allowed_hosts=("www.nfra.gov.cn",),
        seeds=(seed,),
        link_pattern=r"^https://www\.nfra\.gov\.cn/cbircweb/download/downloadPdf\?docId=",
        max_depth=1,
        max_tasks=5,
        interval_seconds=0,
        allow_private_ips=True,
    )
    outcome = crawl_source(config, fetcher=fetcher)
    assert len(outcome.failures) == 0
    assert len(outcome.documents) == 1
    assert outcome.documents[0].download_url == pdf_url
    assert outcome.documents[0].file_type == "pdf"
    assert (
        outcome.documents[0].title
        == "国家金融监督管理总局办公厅关于加强财产保险公司费用分摊管理工作的通知"
    )


def test_pbc_adapter_falls_back_to_zoom_pdf_attachment() -> None:
    """PBC 早期详情页 #zoom 仅含短附件名与 PDF 链接时，应下载 PDF 原件而非把文件名当正文入库。"""
    seed = "https://www.pbc.gov.cn/tiaofasi/144941/3581332/index.html"
    art_url = "https://www.pbc.gov.cn/tiaofasi/144941/3581332/3581710/index.html"
    pdf_url = "https://www.pbc.gov.cn/tiaofasi/144941/3581332/3581710/2018072009282539091.pdf"

    list_html = f"""
    <html><body>
      <a href="{art_url}">关于各商业银行停止在证券交易所证券回购及现券交易的通知</a>
    </body></html>
    """
    art_html = """
    <html>
      <head><title>关于各商业银行停止在证券交易所证券回购及现券交易的通知（银发〔1997〕240号）</title></head>
      <body>
        <h2>关于各商业银行停止在证券交易所证券回购及现券交易的通知（银发〔1997〕240号）</h2>
        <div id="zoom">
          <a href="/tiaofasi/144941/3581332/3581710/2018072009282539091.pdf">关于各商业银行停止在证券交易所证券回购及现券交易的通知（银发〔1997〕240号）.pdf</a>
        </div>
      </body>
    </html>
    """
    fetcher = _FakeFetcher(
        responses={
            seed: FetchResult(
                body=list_html.encode("utf-8"),
                final_url=seed,
                headers={"Content-Type": "text/html; charset=utf-8"},
                encoding="utf-8",
            ),
            art_url: FetchResult(
                body=art_html.encode("utf-8"),
                final_url=art_url,
                headers={"Content-Type": "text/html; charset=utf-8"},
                encoding="utf-8",
            ),
            pdf_url: FetchResult(
                body=SAMPLE_PDF,
                final_url=pdf_url,
                headers={"Content-Type": "application/pdf"},
                encoding="utf-8",
            ),
        }
    )
    config = CrawlConfig(
        adapter="pbc",
        allowed_hosts=("www.pbc.gov.cn",),
        seeds=(seed,),
        link_pattern=r"^https?://www\.pbc\.gov\.cn/tiaofasi/144941/\d+/\d+/index\.html$",
        max_depth=1,
        max_tasks=5,
        interval_seconds=0,
        allow_private_ips=True,
    )
    outcome = crawl_source(config, fetcher=fetcher)
    assert len(outcome.failures) == 0
    assert len(outcome.documents) == 1
    assert outcome.documents[0].download_url == pdf_url
    assert outcome.documents[0].source_page_url == art_url
    assert outcome.documents[0].file_type == "pdf"
    assert (
        outcome.documents[0].title
        == "关于各商业银行停止在证券交易所证券回购及现券交易的通知（银发〔1997〕240号）"
    )


def test_flk_adapter_discovers_and_downloads_signed_pdf() -> None:
    """FLK 适配器应分页查询现行有效法律，通过 download/pc 解析签名直链下载 PDF 并以稳定 URL 入库。"""
    seed = "https://flk.npc.gov.cn/?flfgCodeId=101,102&sxx=3"
    list_api = "https://flk.npc.gov.cn/law-search/search/list"
    meta_url = "https://flk.npc.gov.cn/law-search/download/pc?format=pdf&bbbs=abc123"
    signed_url = "https://flkoss.obs-bj2.cucloud.cn/prod/20260312/bank.pdf?Signature=xyz"

    list_payload = {
        "total": 1,
        "rows": [
            {
                "bbbs": "abc123",
                "title": "中华人民共和国<em class='highlight'>商业银行法</em>",
                "sxx": 3,
            }
        ],
    }
    meta_payload = {
        "code": 200,
        "msg": "操作成功",
        "data": {"url": signed_url},
    }

    class _FlkFetcher(_FakeFetcher):
        def __init__(self) -> None:
            super().__init__(
                responses={
                    seed: FetchResult(
                        body=b"<html><body>flk spa</body></html>",
                        final_url=seed,
                        headers={"Content-Type": "text/html; charset=utf-8"},
                        encoding="utf-8",
                    ),
                    meta_url: FetchResult(
                        body=json.dumps(meta_payload).encode("utf-8"),
                        final_url=meta_url,
                        headers={"Content-Type": "application/json; charset=utf-8"},
                        encoding="utf-8",
                    ),
                    signed_url: FetchResult(
                        body=SAMPLE_PDF,
                        final_url=signed_url,
                        headers={"Content-Type": "application/pdf"},
                        encoding="utf-8",
                    ),
                }
            )
            self.post_calls: list[tuple[str, dict[str, object]]] = []

        def post_json(self, url: str, payload: dict[str, object]) -> FetchResult:
            self.post_calls.append((url, payload))
            assert url == list_api
            return FetchResult(
                body=json.dumps(list_payload).encode("utf-8"),
                final_url=url,
                headers={"Content-Type": "application/json; charset=utf-8"},
                encoding="utf-8",
            )

    fetcher = _FlkFetcher()
    config = CrawlConfig(
        adapter="flk",
        allowed_hosts=("flk.npc.gov.cn", "flkoss.obs-bj2.cucloud.cn"),
        seeds=(seed,),
        link_pattern=r"^https://flk\.npc\.gov\.cn/law-search/download/pc\?format=pdf&bbbs=",
        max_depth=1,
        max_tasks=5,
        interval_seconds=0,
        allow_private_ips=True,
    )
    outcome = crawl_source(config, fetcher=fetcher)
    assert len(outcome.failures) == 0
    assert len(outcome.documents) == 1
    assert outcome.documents[0].download_url == meta_url
    assert outcome.documents[0].source_page_url == "https://flk.npc.gov.cn/detail?id=abc123"
    assert outcome.documents[0].title == "中华人民共和国商业银行法"
    assert outcome.documents[0].file_type == "pdf"
    assert fetcher.post_calls[0][1]["flfgCodeId"] == [101, 102]
    assert fetcher.post_calls[0][1]["sxx"] == [3]


def test_flk_adapter_prefers_docx_over_pdf_when_available() -> None:
    """FLK 适配器应优先下载单栏 OOXML DOCX，避免旧公报双栏扫描 PDF 串行乱码。"""
    seed = "https://flk.npc.gov.cn/?flfgCodeId=210&sxx=3"
    list_api = "https://flk.npc.gov.cn/law-search/search/list"
    pdf_meta_url = "https://flk.npc.gov.cn/law-search/download/pc?format=pdf&bbbs=dep01"
    docx_meta_url = "https://flk.npc.gov.cn/law-search/download/pc?format=docx&bbbs=dep01"
    signed_docx_url = "https://flkoss.obs-bj2.cucloud.cn/prod/20260312/deposit.docx?Signature=ok"
    fake_docx = b"PK\x03\x04fake-ooxml-docx-content"

    class _FlkDocxFetcher(_FakeFetcher):
        def __init__(self) -> None:
            super().__init__(
                responses={
                    pdf_meta_url: FetchResult(
                        body=json.dumps({"code": 200, "data": {"url": "https://flkoss.obs-bj2.cucloud.cn/old.pdf"}}).encode("utf-8"),
                        final_url=pdf_meta_url,
                        headers={"Content-Type": "application/json; charset=utf-8"},
                        encoding="utf-8",
                    ),
                    docx_meta_url: FetchResult(
                        body=json.dumps({"code": 200, "data": {"url": signed_docx_url}}).encode("utf-8"),
                        final_url=docx_meta_url,
                        headers={"Content-Type": "application/json; charset=utf-8"},
                        encoding="utf-8",
                    ),
                    signed_docx_url: FetchResult(
                        body=fake_docx,
                        final_url=signed_docx_url,
                        headers={"Content-Type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"},
                        encoding="utf-8",
                    ),
                }
            )

        def post_json(self, url: str, payload: dict[str, object]) -> FetchResult:
            assert url == list_api
            return FetchResult(
                body=json.dumps(
                    {"total": 1, "rows": [{"bbbs": "dep01", "title": "存款保险条例", "sxx": 3}]}
                ).encode("utf-8"),
                final_url=url,
                headers={"Content-Type": "application/json; charset=utf-8"},
                encoding="utf-8",
            )

    config = CrawlConfig(
        adapter="flk",
        allowed_hosts=("flk.npc.gov.cn", "flkoss.obs-bj2.cucloud.cn"),
        seeds=(seed,),
        link_pattern=r"^https://flk\.npc\.gov\.cn/law-search/download/pc\?format=pdf&bbbs=",
        max_depth=1,
        max_tasks=5,
        interval_seconds=0,
        allow_private_ips=True,
    )
    outcome = crawl_source(config, fetcher=_FlkDocxFetcher())
    assert len(outcome.failures) == 0
    assert len(outcome.documents) == 1
    assert outcome.documents[0].title == "存款保险条例"
    assert outcome.documents[0].file_type == "docx"
    assert outcome.documents[0].content_bytes == fake_docx
    assert outcome.documents[0].download_url == pdf_meta_url


def test_api_driven_adapters_skip_broken_seed_shell_page() -> None:
    """nfra/flk/gov_cn 政策库种子在 depth=0 应直调 API，不受过期 SPA 壳页 404 或超时影响。"""
    seed = "https://www.nfra.gov.cn/cn/view/pages/ItemList.html?itemPId=923&itemId=928"
    api_url = (
        "https://www.nfra.gov.cn/cbircweb/DocInfo/SelectDocByItemIdAndChild"
        "?itemId=928&pageSize=15&pageIndex=1"
    )
    pdf_url = "https://www.nfra.gov.cn/cbircweb/download/downloadPdf?docId=1279049"
    api_payload = {
        "rptCode": 200,
        "data": {
            "total": 1,
            "rows": [{"docId": 1279049, "itemId": 928, "docSubtitle": "测试规范性文件"}],
        },
    }
    fetcher = _FakeFetcher(
        responses={
            seed: RuntimeError("HTTP Error 404: Not Found"),
            api_url: FetchResult(
                body=json.dumps(api_payload).encode("utf-8"),
                final_url=api_url,
                headers={"Content-Type": "application/json; charset=utf-8"},
                encoding="utf-8",
            ),
            pdf_url: FetchResult(
                body=SAMPLE_PDF,
                final_url=pdf_url,
                headers={"Content-Type": "application/pdf"},
                encoding="utf-8",
            ),
        }
    )
    config = CrawlConfig(
        adapter="nfra",
        allowed_hosts=("www.nfra.gov.cn",),
        seeds=(seed,),
        link_pattern=r"^https://www\.nfra\.gov\.cn/cbircweb/download/downloadPdf\?docId=",
        max_depth=1,
        max_tasks=5,
        interval_seconds=0,
        allow_private_ips=True,
    )
    outcome = crawl_source(config, fetcher=fetcher)
    assert len(outcome.failures) == 0
    assert len(outcome.documents) == 1
    assert seed not in fetcher.calls


def test_fetcher_retries_transient_timeout_and_does_not_retry_404(monkeypatch) -> None:
    """Fetcher._open 对瞬时超时应重试成功，对 HTTP 404 不应无意义重试。"""
    from email.message import Message
    from io import BytesIO
    from urllib.error import HTTPError
    from urllib.request import Request

    from app.crawler.fetch import Fetcher

    monkeypatch.setattr("app.crawler.fetch.time.sleep", lambda _s: None)
    cfg = CrawlConfig(
        adapter="generic",
        allowed_hosts=("example.com",),
        seeds=("https://example.com/",),
        interval_seconds=0,
        allow_private_ips=True,
        max_retries=2,
    )
    fetcher = Fetcher(cfg)

    class _DummyResp:
        status = 200
        headers = Message()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, _n=-1):
            return b"ok"

        def geturl(self):
            return "https://example.com/ok"

    attempts = {"n": 0}

    def _flaky_open(_req, timeout=20):
        attempts["n"] += 1
        if attempts["n"] < 2:
            raise TimeoutError("read timed out")
        return _DummyResp()

    monkeypatch.setattr(fetcher._opener, "open", _flaky_open)
    res = fetcher._open(Request("https://example.com/ok"))
    assert res.body == b"ok"
    assert attempts["n"] == 2

    attempts_404 = {"n": 0}

    def _always_404(req, timeout=20):
        attempts_404["n"] += 1
        raise HTTPError(req.full_url, 404, "Not Found", Message(), BytesIO(b""))

    monkeypatch.setattr(fetcher._opener, "open", _always_404)
    with pytest.raises(HTTPError):
        fetcher._open(Request("https://example.com/missing"))
    assert attempts_404["n"] == 1

