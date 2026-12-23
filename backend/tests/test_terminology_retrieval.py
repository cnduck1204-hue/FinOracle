"""Tests for generic financial terminology expansion and multi-query fusion."""

from app.rag.retrieval.hybrid import RetrievedChunk
from app.rag.retrieval.terminology import expand_financial_query, fuse_query_hits


def test_expand_financial_query_is_generic_and_preserves_original():
    q = "券商保本承诺 稳赚不赔 法律禁令"
    expanded = expand_financial_query(q)
    assert expanded is not None
    assert expanded.startswith(q)
    assert "证券公司" in expanded
    assert "收益" in expanded
    assert "赔偿损失" in expanded

    # Other domains expand cleanly too
    assert "独立董事" in (expand_financial_query("独董任职资格") or "")
    assert "财产保险" in (expand_financial_query("财险短险规定") or "")
    assert "信息披露" in (expand_financial_query("上市公司信披违约") or "")
    assert "代理销售" in (expand_financial_query("银行飞单风险") or "")
    assert "同一借款人" in (
        expand_financial_query("银行贷款授信集中度 单一借款人上限") or ""
    )

    # Exact locators and unrelated queries stay untouched
    assert expand_financial_query("《证券法》第一百三十五条") is None
    assert expand_financial_query("券商第135条") is None
    assert expand_financial_query("普通天气查询") is None


def test_fuse_query_hits_preserves_primary_metadata_and_adds_expanded():
    primary = [
        RetrievedChunk(chunk_id=1, score=0.03, dense_rank=1, keyword_rank=2),
        RetrievedChunk(chunk_id=2, score=0.02, dense_rank=2),
    ]
    expanded = [
        RetrievedChunk(chunk_id=3, score=0.04, dense_rank=1, keyword_rank=1),
        RetrievedChunk(chunk_id=1, score=0.03, dense_rank=2, keyword_rank=1),
    ]
    fused = fuse_query_hits(primary, expanded, limit=3)
    # Rank-2 primary (1/62) stays slightly above rank-1 synonym-only (0.7/61) to prevent dilution.
    assert [h.chunk_id for h in fused] == [1, 2, 3]
    assert fused[0].retrieval_source == "primary"
    assert fused[0].dense_rank == 1 and fused[0].keyword_rank == 2
    assert fused[1].retrieval_source == "primary"
    assert fused[2].retrieval_source == "terminology_expansion"

    # Rank-1 synonym-only (0.92/61=0.01508) stays below rank-1..6 primary hits
    # while breaking cleanly into top-10 above weaker rank-7..15 primary hits.
    deep_primary = [RetrievedChunk(chunk_id=10 + i, score=0.01) for i in range(15)]
    boosted = fuse_query_hits(deep_primary, expanded, limit=12)
    assert 3 in [h.chunk_id for h in boosted[:10]]
    assert boosted[0].chunk_id == 10


def test_bare_unmatched_regulation_caps_confidence_below_high():
    from datetime import date
    from uuid import uuid4

    from app.schemas.search import SearchDocument, SearchResult, SearchVersion
    from app.services.search_match import compute_hit_confidence

    common = dict(
        chunk_id=1,
        score=0.033,
        dense_rank=1,
        dense_score=0.82,
        keyword_rank=1,
        keyword_score=5.0,
        version=SearchVersion(
            id=uuid4(),
            document_number=None,
            version_note=None,
            published_date=None,
            effective_date=date(2024, 1, 1),
            validity_status="effective",
            source_url=None,
        ),
        ordinal=1,
        chapter="",
        section="",
        article="",
        heading="",
        page_start=None,
        page_end=None,
        content="保险资金运用应当遵循稳健安全原则，投资权益类资产比例另有规定。",
    )
    other = SearchResult(
        **common,
        document=SearchDocument(id=uuid4(), title="中华人民共和国保险法", issuer=None),
    )
    conf_miss = compute_hit_confidence(
        other,
        query="保险资金运用管理办法 保险公司投资权益类资产账面余额比例上限",
        as_of=date(2026, 12, 23),
    )
    assert conf_miss.level != "high" and conf_miss.score <= 65
    assert any("未定位到所提制度名称" in r for r in conf_miss.reasons)

    matched = SearchResult(
        **common,
        document=SearchDocument(id=uuid4(), title="保险资金运用管理办法", issuer=None),
    )
    conf_hit = compute_hit_confidence(
        matched,
        query="保险资金运用管理办法 保险公司投资权益类资产账面余额比例上限",
        as_of=date(2026, 12, 23),
    )
    assert conf_hit.level == "high"
