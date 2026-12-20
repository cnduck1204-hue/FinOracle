"""Search policy regression tests independent of production data and services."""

import asyncio
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from app.agent.turn_trace import capture_searches
from app.schemas.search import SearchRequest, SearchResponse
from app.services import search as service


@pytest.mark.parametrize("cached", [False, True])
def test_search_trace_includes_version_scope_on_both_paths(monkeypatch, cached):
    request = SearchRequest(query="单条查询", pipeline="graph-hybrid")
    response = SearchResponse(
        query=request.query, pipeline=request.pipeline, results=[]
    )
    versions = [uuid4()]
    monkeypatch.setattr(
        service.DocumentVersionRepository,
        "published_ids",
        AsyncMock(return_value=versions),
    )
    cache = SimpleNamespace(
        enabled=True,
        get_kb_version=AsyncMock(return_value=1),
        search_key=Mock(return_value="key"),
        get_search=AsyncMock(return_value=response if cached else None),
        set_search=AsyncMock(),
    )
    session = SimpleNamespace(begin=nullcontext)
    pipeline = SimpleNamespace(
        name=request.pipeline,
        unavailable_reason=None,
        ingest=SimpleNamespace(name="structured"),
        retrieval=SimpleNamespace(retrieve=AsyncMock(return_value=[])),
    )
    registry = SimpleNamespace(get=lambda _: pipeline)
    owner = {}
    with capture_searches(owner):
        asyncio.run(service.search(request, session, registry, cache=cache))
    [trace] = owner["searches"]
    assert trace["cache_hit"] is cached
    assert trace["versions"] == 1
    assert trace["hits"] == []
    assert trace["request"]["query"] == request.query


def test_coverage_neighbours_respect_structure_and_bound():
    from app.rag.retrieval.coverage import neighbours

    def loc(i, chapter="监管", section="第一节 风险管理要求"):
        return SimpleNamespace(id=500 + i, ordinal=i, chapter=chapter, section=section)

    seed = loc(10)
    definition = loc(1, "第一章 总则", "")
    rows = [
        definition,
        loc(2, "第一章 总则", ""),
        loc(8, "无关章节"),
        loc(9),
        seed,
        loc(11),
        loc(12),
        loc(13),
        loc(14),
        loc(15, section="第二节 附则"),
    ]
    found = neighbours(seed, [seed, definition], rows)
    assert set(found) == {502, 509, 511, 512, 513}
    assert len(found) == len(set(found))


@pytest.mark.parametrize(
    "query", ["请定位第十一条的原文", "披露比例如何计算", "试行办法的监管要求", ""]
)
def test_narrow_queries_do_not_expand(query):
    from app.rag.retrieval.coverage import broad_query

    assert not broad_query(query)


@pytest.mark.parametrize("allowed", [True, False])
def test_expansion_respects_version_and_direct_citations(allowed):
    from app.rag.retrieval.coverage import expand_section
    from app.rag.retrieval.hybrid import RetrievedChunk

    version = SimpleNamespace(id=uuid4())
    other = SimpleNamespace(id=uuid4())

    def row(i, v=version):
        return (
            SimpleNamespace(
                id=i, ordinal=i, version_id=v.id, chapter="监管", section="流动性要求"
            ),
            v,
            None,
        )

    rows = [row(10), row(12), row(51, other), row(52, other), row(53, other)]
    hits = [
        RetrievedChunk(chunk.id, score=1 / rank, retrieval_source=source)
        for rank, ((chunk, _, _), source) in enumerate(
            zip(
                rows,
                [
                    "primary",
                    "primary",
                    "graph_direct_citation",
                    "graph_supplementary",
                    "graph_supplementary",
                ],
                strict=True,
            ),
            1,
        )
    ]
    extra = [row(9), row(11, other)]
    repo = SimpleNamespace(
        article_locations=AsyncMock(return_value=[r[0] for r in extra]),
        published_with_context=AsyncMock(return_value=extra),
    )
    result, _ = asyncio.run(
        expand_section(repo, hits, rows, [version.id] if allowed else [], "流动性要求")
    )
    if not allowed:
        assert result == hits
        repo.article_locations.assert_not_awaited()
        return
    assert [x.chunk_id for x in result] == [10, 12, 51, 52, 9]
    assert result[-1].seed_chunk_id == 10
    assert result[-1].retrieval_source == "structural_neighbour"
    assert result[-1].dense_rank is None
