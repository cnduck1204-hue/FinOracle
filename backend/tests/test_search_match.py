"""Offline, paired A/B probes. A row is a fixed query–candidate, not a legal gold label."""

import asyncio
from contextlib import nullcontext
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import UUID

import httpx
import pytest

from app.cache import search_cache
from app.core.config import RerankSettings
from app.rag.retrieval.rerank import HttpReranker
from app.schemas.search import SearchRequest, SearchResponse, SearchResult
from app.services import search as service
from app.services.search import _attach_confidence, compute_hit_confidence
from eval import legacy_search_confidence as legacy

DAY = date(2026, 12, 13)
QUERY = "资本充足率"


def hit(**updates) -> SearchResult:
    row = SearchResult(
        chunk_id=1,
        score=0.8,
        dense_rank=1,
        dense_score=0.85,
        keyword_rank=1,
        keyword_score=10,
        document=dict(id=UUID(int=1), title="测试办法", issuer=None),
        version=dict(
            id=UUID(int=2),
            document_number=None,
            version_note=None,
            published_date=None,
            effective_date=DAY,
            expiry_date=DAY + timedelta(days=1),
            validity_status="effective",
            source_url=None,
        ),
        ordinal=1,
        chapter="",
        section="",
        article="第一条",
        heading="",
        content="资本充足率不得低于百分之八",
        page_start=1,
        page_end=1,
    )
    return row.model_copy(update=updates)


def response(*rows, query=QUERY, day=DAY, **kwargs):
    return _attach_confidence(
        SearchResponse(query=query, pipeline="structured-hybrid", results=list(rows)),
        as_of=day,
        **kwargs,
    )


@pytest.mark.parametrize(
    "domain,lo,hi",
    [("logit", -1000, 2000), ("probability", 0, 1000), ("unknown", -1000, 2000)],
)
def test_paired_rerank_domain_sweep_and_thresholds(domain, lo, hi):
    base = hit(rerank_rank=1, rerank_score_domain=domain)
    rows = [
        base.model_copy(update={"rerank_score": i / 1000}) for i in range(lo, hi + 1)
    ]
    old = [legacy.compute_hit_confidence(r, as_of=DAY).score for r in rows]
    scores = [compute_hit_confidence(r, query=QUERY, as_of=DAY) for r in rows]
    if domain == "probability":
        assert max(b - a for a, b in zip(old, old[1:])) == 17
        assert {54, 55, 56, 79, 80, 81} <= {s.score for s in scores}
    else:
        assert sum(a > b for a, b in zip(old, old[1:])) == 2
        assert max(a - b for a, b in zip(old, old[1:])) == 51
    if domain == "unknown":
        assert len({s.score for s in scores}) == 1
        assert any("未计入" in r for r in scores[0].reasons)
    assert all(0 <= b.score - a.score <= 1 for a, b in zip(scores, scores[1:]))
    for s in scores:
        assert s.level == (
            "high" if s.score >= 80 else "low" if s.score < 55 else "medium"
        )


def test_explicit_provider_domain_not_guessed_from_values():
    for domain in ("logit", "probability", "unknown"):
        settings = RerankSettings(_env_file=None, rerank_score_domain=domain)
        assert HttpReranker(settings).score_domain == domain
    # Malformed probabilities are not silently reinterpreted as logits.
    for invalid in (-0.01, 1.01, float("nan"), float("inf"), None):
        r = hit(rerank_rank=1, rerank_score=invalid, rerank_score_domain="probability")
        assert (
            compute_hit_confidence(r, as_of=DAY).score
            == compute_hit_confidence(hit(), as_of=DAY).score
        )
        assert any("未计入" in x for x in compute_hit_confidence(r, as_of=DAY).reasons)


def test_dense_monotonic_across_old_floors_and_missing_does_not_mean_agreement():
    base = hit()
    rows = [
        base.model_copy(update={"dense_score": i / 1000}) for i in range(-1000, 1001)
    ]
    old = [legacy.compute_hit_confidence(r, as_of=DAY).score for r in rows]
    scores = [compute_hit_confidence(r, query=QUERY, as_of=DAY).score for r in rows]
    assert max(b - a for a, b in zip(old, old[1:])) >= 16
    assert all(0 <= b - a <= 1 for a, b in zip(scores, scores[1:]))
    for missing in (None, float("nan"), 1.01):
        row = hit(dense_score=missing)
        assert legacy.compute_hit_confidence(row, as_of=DAY).score == 90
        assert compute_hit_confidence(row, query=QUERY, as_of=DAY).score < 55


def test_date_edges_with_current_historical_and_upcoming_intent():
    tomorrow = DAY + timedelta(days=1)
    yesterday = DAY - timedelta(days=1)
    row = hit()
    assert legacy.compute_hit_confidence(row, as_of=tomorrow).score == 94
    for day, note, level in [
        (yesterday, "尚未生效", "low"),
        (DAY, "登记有效", "high"),
        (tomorrow, "已到失效日", "low"),
    ]:
        [item] = response(row, day=day).results
        assert item.temporal_note == note
        assert item.confidence.level == level
    assert (
        response(row, day=yesterday, temporal_mode="upcoming")
        .results[0]
        .confidence.level
        == "high"
    )
    old = hit(version=row.version.model_copy(update={"validity_status": "repealed"}))
    [historical] = response(old, temporal_mode="historical").results
    assert (
        historical.confidence.level == "high"
        and "当前已废止" in historical.temporal_note
    )
    [current] = response(old, query="现行资本充足率", temporal_mode="all").results
    assert current.confidence.level == "low"
    unknown = hit(version=row.version.model_copy(update={"effective_date": None}))
    assert "缺少生效日" in response(unknown).results[0].temporal_note
    conflict = hit(version=row.version.model_copy(update={"expiry_date": DAY}))
    item = response(conflict).results[0]
    assert "冲突" in item.temporal_note and item.confidence.level == "low"


def test_duplicate_fragments_do_not_cover_missing_law_or_article():
    query = "《测试办法》第一、二条和《测试条例》第一条"
    rows = [hit(chunk_id=i, content=f"片段{i}") for i in (1, 2, 3)]
    a = [
        r.model_copy(update={"confidence": legacy.compute_hit_confidence(r, as_of=DAY)})
        for r in rows
    ]
    overall = legacy.compute_search_confidence(a)
    assert any("相互印证" in r for r in overall.reasons)
    single = response(rows[0], query=query)
    scoped = response(*rows, query=query)
    assert scoped.confidence is None and scoped.coverage == single.coverage
    assert scoped.coverage.unique_hit_count == 1
    assert scoped.coverage.gaps == [
        "未定位到《测试办法》第2条",
        "未定位到《测试条例》第1条",
    ]
    assert scoped.results[0].confidence == single.results[0].confidence
    assert single.results[0].confidence.level == "high"
    assert [r.chunk_id for r in scoped.results] == [1, 2, 3]
    assert [r.score for r in scoped.results] == [r.score for r in rows]
    new = hit(version=rows[0].version.model_copy(update={"id": UUID(int=3)}))
    distinct = response(new, *rows, query=query).coverage
    assert (
        distinct.document_count,
        distinct.version_count,
        distinct.unique_hit_count,
    ) == (1, 2, 2)


def test_exact_location_is_not_a_claim_of_complete_basis():
    query = "《测试办法》第19条和第二十条公式"
    stub = hit(article="第十九条", content="资本充足率计算公式为：")
    complete = hit(
        article="第二十条", content="杠杆率计算公式为：杠杆率=一级资本净额/调整后余额"
    )
    wrong = hit(article="第十九条之一", content="参见第十九条")
    result = response(stub, complete, wrong, query=query)
    assert [r.confidence.level for r in result.results] == ["high", "high", "low"]
    assert "公式" in result.results[0].confidence.reasons[0]
    assert result.coverage.gaps == ["命中条文缺少可辨识的公式，请核对原件"]
    assert response(complete, query="《测试办法》第二十条公式").coverage.gaps == []
    other = hit(
        document=stub.document.model_copy(update={"title": "其他办法"}),
        article="第十九条",
    )
    assert response(other, query=query).results[0].confidence.level == "low"
    assert (
        response(hit(), query="资本充足率有哪些例外").results[0].confidence.level
        != "high"
    )


def test_mentions_and_toc_do_not_fill_missing_attachments():
    query = "附件19和附件23、系统重要性银行附加规定"
    toc = hit(content="目录：附件19 附件23 系统重要性银行附加监管规定")
    result = response(toc, query=query)
    assert result.results[0].confidence.level == "low"
    assert len(result.coverage.gaps) == 3
    first = hit(
        document=toc.document.model_copy(update={"title": "附件19：余额计算方法"})
    )
    assert response(first, query="附件19").coverage.gaps == []
    assert response(first, query="附件1").coverage.gaps


def test_old_cache_scores_are_recomputed_and_key_partitions_display_policy(monkeypatch):
    row = hit()
    stale = legacy.compute_hit_confidence(row, as_of=DAY)
    raw = SearchResponse(
        query=QUERY,
        pipeline="test",
        results=[row.model_copy(update={"confidence": stale})],
        confidence=stale,
    )
    blob = raw.model_dump(exclude_unset=True)
    assert "coverage" not in blob and "rerank_score_domain" not in blob["results"][0]
    fresh = _attach_confidence(SearchResponse.model_validate(blob), as_of=DAY)
    assert fresh.confidence is None and fresh.results[0].confidence != stale
    assert _attach_confidence(fresh, as_of=DAY) == fresh
    assert raw.confidence == stale
    args = dict(
        pipeline="structured-hybrid",
        query=QUERY,
        version_ids=[row.version.id],
        top_k=5,
        include_repealed=True,
        include_not_yet_effective=True,
        validity_status=None,
        use_rerank=True,
        rerank_model="mock",
        as_of=DAY,
        temporal_mode="all",
        rerank_score_domain="logit",
    )
    key = search_cache.SearchCache.search_key(1, **args)
    for delta in (
        {"top_k": 1},
        {"as_of": DAY + timedelta(days=1)},
        {"temporal_mode": "current"},
        {"rerank_score_domain": "probability"},
        {"use_rerank": False},
        {"version_ids": []},
    ):
        assert search_cache.SearchCache.search_key(1, **(args | delta)) != key
    monkeypatch.setattr(search_cache, "_MATCH_VERSION", "future")
    assert search_cache.SearchCache.search_key(1, **args) != key


@pytest.mark.parametrize("score", [None, "nan", "inf", False, []])
def test_unusable_rerank_payload_takes_existing_fallback_path(score):
    async def run():
        def reply(request):
            return httpx.Response(200, json={"results": [{"index": 0, "score": score}]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
            reranker = HttpReranker(
                RerankSettings(
                    _env_file=None,
                    rerank_base_url="http://localhost/mock",
                    dashscope_api_key=None,
                    rerank_api_key=None,
                ),
                client=client,
            )
            with pytest.raises(ValueError, match="Invalid reranker score"):
                await reranker.rerank(QUERY, ["甲", "乙"], top_n=1)

    asyncio.run(run())


def test_warm_search_rescores_populated_legacy_payload_even_for_unfiltered_scope(
    monkeypatch,
):
    row = hit()
    stale = legacy.compute_hit_confidence(row, as_of=DAY)
    raw = SearchResponse(
        query=QUERY,
        pipeline="test",
        results=[row.model_copy(update={"confidence": stale})],
        confidence=stale,
    )
    cache = SimpleNamespace(
        enabled=True,
        get_kb_version=AsyncMock(return_value=1),
        search_key=Mock(return_value="old"),
        get_search=AsyncMock(return_value=raw),
    )
    monkeypatch.setattr(
        service.DocumentVersionRepository,
        "published_ids",
        AsyncMock(return_value=[row.version.id]),
    )
    pipeline = SimpleNamespace(
        name="test",
        unavailable_reason=None,
        ingest=SimpleNamespace(name="structured"),
        retrieval=SimpleNamespace(retrieve=AsyncMock()),
    )
    registry = SimpleNamespace(get=lambda _: pipeline)
    day = DAY + timedelta(days=1)
    req = SearchRequest(query=QUERY, temporal_mode="all", as_of=day, rerank=False)
    fresh = asyncio.run(
        service.search(req, SimpleNamespace(begin=nullcontext), registry, cache=cache)
    )
    assert cache.search_key.call_args.kwargs["as_of"] == day
    assert fresh.coverage.as_of == day and fresh.confidence is None
    assert fresh.results[0].confidence.level == "low"
    assert fresh.results[0].temporal_note == "已到失效日"
    assert fresh.results[0].score == row.score
    pipeline.retrieval.retrieve.assert_not_awaited()


def test_historical_year_overlap_does_not_change_reference_day_or_scope():
    current = hit()
    old = hit(
        version=current.version.model_copy(
            update={
                "id": UUID(int=20),
                "effective_date": date(2020, 11, 2),
                "expiry_date": date(2022, 1, 1),
                "validity_status": "repealed",
            }
        )
    )
    query = "《测试办法》第一条2020 年适用的要求"
    scoped = response(current, old, query=query)
    assert scoped.coverage.as_of == DAY
    assert [r.confidence.level for r in scoped.results] == ["low", "high"]
    assert "已废止" in scoped.results[1].temporal_note
    assert "有交集" in scoped.results[1].confidence.reasons[-1]
    assert "未指定具体日期" in scoped.coverage.gaps[0]
    expired = response(old, query=query.replace("2020", "2022"))
    assert expired.results[0].confidence.level == "low"
    assert any("未找到" in g for g in expired.coverage.gaps)
    uncertain = hit(version=old.version.model_copy(update={"expiry_date": None}))
    assert (
        "不能确认" in response(uncertain, query=query).results[0].confidence.reasons[0]
    )
    explicit = response(old, query=query, explicit_date=True)
    assert explicit.results[0].confidence.level == "low"
    assert "指定基准日" in explicit.coverage.gaps[0]


@pytest.mark.parametrize(
    "text",
    [
        "2019年和2020年",
        "银发〔2020〕3号",
        "2020年版",
        "2020年2月",
        "2020年与现行",
        "2020-2022年",
    ],
)
def test_ambiguous_year_does_not_infer_effectivity(text):
    scoped = response(hit(), query=f"《测试办法》第一条{text}")
    assert scoped.results[0].confidence.level == "high"
    assert any("未推定适用日期" in g for g in scoped.coverage.gaps)


def test_act_name_normalization_keeps_edition_and_instrument_distinct():
    row = hit(
        document=hit().document.model_copy(update={"title": "中华人民共和国商业银行法"})
    )
    scoped = response(row, query="《商业银行法》第1条")
    assert scoped.coverage.gaps == []
    assert scoped.results[0].confidence.level == "high"
    assert (
        response(row, query="商业银行法（试行）第一条").results[0].confidence.level
        == "low"
    )
    for q in ["《商业银行法（试行）》第一条", "《商业银行法实施条例》第一条"]:
        other = response(row, query=q)
        assert other.coverage.gaps and other.results[0].confidence.level == "low"


@pytest.mark.parametrize("separator", ["", " ", "的"])
def test_unquoted_wrong_regulation_cannot_borrow_an_article(separator):
    candidate = hit()
    candidate.document.title = "商业银行资本管理办法"
    for name, expected in [
        ("虚构银行资本管理办法", "low"),
        ("商业银行资本管理办法", "high"),
        ("请查询商业银行资本管理办法", "high"),
    ]:
        query = f"{name}{separator}第一条 资本充足率"
        assert compute_hit_confidence(candidate, query=query, as_of=DAY).level == expected
