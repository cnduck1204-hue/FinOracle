"""图谱增强混合检索（graph-hybrid）的单元测试与数据库扩展查询测试。"""

import asyncio
import logging
from uuid import uuid4

from app.models.document import Document, DocumentChunk, DocumentVersion
from app.models.graph import DocumentRelation, RelationMention
from app.rag import DEFAULT_INGEST
from app.rag.indexing import SearchHit
from app.rag.models import DirectCitationHit, GraphExpansion
from app.rag.pipelines import GRAPH_HYBRID_PIPELINE, STRUCTURED_PIPELINE
from app.rag.pipelines.graph_hybrid import GraphHybridRetriever
from app.repositories.graph import GraphRepository
from tests.worker_support import run_with_database


class _CountingEmbedding:
    model_id = "fake-embed"

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def embed_query(self, text: str) -> list[float]:
        self.calls.append(text)
        return [0.1, 0.2, 0.3]


class _FakeVectorStore:
    def __init__(
        self,
        *,
        dense_by_scope: dict[frozenset, list[SearchHit]],
        keyword_by_scope: dict[frozenset, list[SearchHit]],
    ) -> None:
        self.dense_by_scope = dense_by_scope
        self.keyword_by_scope = keyword_by_scope
        self.dense_scopes: list[tuple] = []
        self.keyword_scopes: list[tuple] = []

    def search_dense(self, vector, *, version_ids, limit):
        key = frozenset(version_ids)
        self.dense_scopes.append(tuple(version_ids))
        return list(self.dense_by_scope.get(key, []))[:limit]

    def search_keywords(self, query, *, version_ids, limit):
        key = frozenset(version_ids)
        self.keyword_scopes.append(tuple(version_ids))
        return list(self.keyword_by_scope.get(key, []))[:limit]


def test_graph_hybrid_passthrough_when_no_relations(caplog):
    v1 = uuid4()
    embed = _CountingEmbedding()
    store = _FakeVectorStore(
        dense_by_scope={frozenset([v1]): [SearchHit(10, 0.9), SearchHit(11, 0.8)]},
        keyword_by_scope={frozenset([v1]): [SearchHit(11, 5.0), SearchHit(12, 3.0)]},
    )
    retriever = GraphHybridRetriever(embed, store)

    async def empty_lookup(seeds, allowed):
        return GraphExpansion()

    with caplog.at_level(logging.INFO):
        hits = asyncio.run(
            retriever.retrieve(
                "秘密查询词",
                version_ids=[v1],
                limit=5,
                graph_lookup=empty_lookup,
            )
        )

    assert [h.chunk_id for h in hits] == [11, 10, 12]
    assert all(h.graph_rank is None for h in hits)
    assert len(embed.calls) == 1
    assert "graph_hybrid_retrieve" in caplog.text
    # 日志不得泄露用户查询内容
    assert "秘密查询词" not in caplog.text


def test_graph_hybrid_injects_direct_citations_and_supplementary_without_reembedding():
    v_sub, v_law = uuid4(), uuid4()
    all_scope = frozenset([v_sub, v_law])
    law_scope = frozenset([v_law])

    embed = _CountingEmbedding()
    store = _FakeVectorStore(
        dense_by_scope={
            all_scope: [
                SearchHit(1, 0.95),
                SearchHit(2, 0.85),
                SearchHit(3, 0.75),
                SearchHit(4, 0.65),
                SearchHit(5, 0.55),
                SearchHit(6, 0.45),
            ],
            law_scope: [
                SearchHit(201, 0.88),
                SearchHit(202, 0.80),
                SearchHit(203, 0.70),
            ],
        },
        keyword_by_scope={
            all_scope: [
                SearchHit(1, 9.0),
                SearchHit(2, 8.0),
                SearchHit(3, 7.0),
                SearchHit(4, 6.0),
                SearchHit(5, 5.0),
                SearchHit(6, 4.0),
            ],
            law_scope: [SearchHit(202, 6.0), SearchHit(201, 5.0)],
        },
    )
    retriever = GraphHybridRetriever(embed, store, max_extra=3)

    async def fake_lookup(seeds, allowed):
        assert seeds[:2] == [1, 2]
        return GraphExpansion(
            direct_citations=(DirectCitationHit(1, 100, "cites"),),
            related_version_ids=(v_law,),
        )

    hits = asyncio.run(
        retriever.retrieve(
            "资产风险分类违规处罚",
            version_ids=[v_sub, v_law],
            limit=6,
            graph_lookup=fake_lookup,
        )
    )

    # 只调用一次向量化（三阶段受限补充召回复用一阶段查询向量）
    assert len(embed.calls) == 1
    assert len(hits) == 6
    hit_ids = [h.chunk_id for h in hits]
    # 核心主命中保留，同时直接引用条文 100 和 1 跳补充条文 201、202 被补入（共 3 条，受 max_extra 限制）
    assert 1 in hit_ids and 2 in hit_ids and 3 in hit_ids
    assert 100 in hit_ids
    assert 201 in hit_ids and 202 in hit_ids
    assert 203 not in hit_ids
    # 直接引用条文 100 应排在较前位置且带有 graph_rank
    by_id = {h.chunk_id: h for h in hits}
    assert by_id[100].graph_rank == 1
    assert by_id[100].dense_rank is None
    assert by_id[201].graph_rank is not None


def test_graph_hybrid_boosts_already_retrieved_chunk_without_duplicating():
    v1, v2 = uuid4(), uuid4()
    all_scope = frozenset([v1, v2])
    embed = _CountingEmbedding()
    store = _FakeVectorStore(
        dense_by_scope={all_scope: [SearchHit(1, 0.9), SearchHit(2, 0.8)]},
        keyword_by_scope={all_scope: [SearchHit(1, 8.0), SearchHit(2, 7.0)]},
    )
    retriever = GraphHybridRetriever(embed, store, max_extra=2)

    async def fake_lookup(seeds, allowed):
        # 2 已经在一阶段命中，只应加权印证，不应重复出现
        return GraphExpansion(
            direct_citations=(DirectCitationHit(1, 2, "cites"),),
            related_version_ids=(),
        )

    hits = asyncio.run(
        retriever.retrieve(
            "查询", version_ids=[v1, v2], limit=5, graph_lookup=fake_lookup
        )
    )

    assert len(hits) == 2
    assert {h.chunk_id for h in hits} == {1, 2}
    chunk2 = next(h for h in hits if h.chunk_id == 2)
    assert chunk2.graph_rank == 1
    assert chunk2.dense_rank == 2


def test_graph_repository_expansion_for_chunks_filters_and_resolves(tmp_path):
    async def scenario(env):
        # 构造 4 部制度：子办法(published)、上位法(published)、语义相近制度(published)、未发布/不在范围制度
        sub_doc_id, law_doc_id, sem_doc_id, draft_doc_id = (
            uuid4(),
            uuid4(),
            uuid4(),
            uuid4(),
        )
        sub_ver_id, law_ver_id, sem_ver_id, draft_ver_id = (
            uuid4(),
            uuid4(),
            uuid4(),
            uuid4(),
        )

        async with env.sessions() as session, session.begin():
            session.add_all(
                [
                    Document(id=sub_doc_id, title="商业银行风险分类办法"),
                    Document(id=law_doc_id, title="中华人民共和国商业银行法"),
                    Document(id=sem_doc_id, title="语义相似参考文件"),
                    Document(id=draft_doc_id, title="未发布上位法"),
                ]
            )
            await session.flush()
            session.add_all(
                [
                    DocumentVersion(
                        id=sub_ver_id,
                        document_id=sub_doc_id,
                        file_name="sub.md",
                        file_type="md",
                        size_bytes=10,
                        sha256="a" * 64,
                        object_key="k1",
                        status="published",
                        parse_options={},
                    ),
                    DocumentVersion(
                        id=law_ver_id,
                        document_id=law_doc_id,
                        file_name="law.md",
                        file_type="md",
                        size_bytes=10,
                        sha256="b" * 64,
                        object_key="k2",
                        status="published",
                        parse_options={},
                    ),
                    DocumentVersion(
                        id=sem_ver_id,
                        document_id=sem_doc_id,
                        file_name="sem.md",
                        file_type="md",
                        size_bytes=10,
                        sha256="c" * 64,
                        object_key="k3",
                        status="published",
                        parse_options={},
                    ),
                    DocumentVersion(
                        id=draft_ver_id,
                        document_id=draft_doc_id,
                        file_name="draft.md",
                        file_type="md",
                        size_bytes=10,
                        sha256="d" * 64,
                        object_key="k4",
                        status="ready",
                        parse_options={},
                    ),
                ]
            )
            await session.flush()

            sub_chunk = DocumentChunk(
                version_id=sub_ver_id,
                document_id=sub_doc_id,
                ingest=DEFAULT_INGEST,
                ordinal=1,
                chapter="",
                section="",
                article="第四十八条",
                heading="",
                part=1,
                part_count=1,
                content="违反本办法的，依照《商业银行法》第七十四条第二款处罚。",
                content_sha256="1" * 64,
                sources=[],
            )
            law_chunk = DocumentChunk(
                version_id=law_ver_id,
                document_id=law_doc_id,
                ingest=DEFAULT_INGEST,
                ordinal=1,
                chapter="",
                section="",
                article="第七十四条",
                heading="",
                part=1,
                part_count=1,
                content="商业银行有下列情形之一的，由国务院银行业监督管理机构责令改正并处罚款。",
                content_sha256="2" * 64,
                sources=[],
            )
            session.add_all([sub_chunk, law_chunk])
            await session.flush()

            # 合法的 based_on + 条文提及（带“第二款”后缀，应归并匹配“第七十四条”）
            rel_based = DocumentRelation(
                source_version_id=sub_ver_id,
                source_document_id=sub_doc_id,
                target_document_id=law_doc_id,
                target_title="中华人民共和国商业银行法",
                target_key="中华人民共和国商业银行法",
                relation_type="based_on",
                method="rule",
                confidence=85,
                review_status="confirmed",
            )
            # 语义推断边（必须被忽略！）
            rel_semantic = DocumentRelation(
                source_version_id=sub_ver_id,
                source_document_id=sub_doc_id,
                target_document_id=sem_doc_id,
                target_title="语义相似参考文件",
                target_key="语义相似参考文件",
                relation_type="related",
                method="semantic",
                confidence=80,
                review_status="auto",
            )
            # 指向未发布版本的边（必须被忽略！）
            rel_draft = DocumentRelation(
                source_version_id=sub_ver_id,
                source_document_id=sub_doc_id,
                target_document_id=draft_doc_id,
                target_title="未发布上位法",
                target_key="未发布上位法",
                relation_type="based_on",
                method="rule",
                confidence=90,
                review_status="confirmed",
            )
            session.add_all([rel_based, rel_semantic, rel_draft])
            await session.flush()

            session.add(
                RelationMention(
                    relation_id=rel_based.id,
                    ordinal=1,
                    chunk_id=sub_chunk.id,
                    relation_type="cites",
                    cited_article="第七十四条第二款",
                    excerpt="依照《商业银行法》第七十四条第二款处罚",
                )
            )

        async with env.sessions() as session, session.begin():
            expansion = await GraphRepository(session).expansion_for_chunks(
                [sub_chunk.id],
                [sub_ver_id, law_ver_id, sem_ver_id],
            )

        assert len(expansion.direct_citations) == 1
        assert expansion.direct_citations[0].seed_chunk_id == sub_chunk.id
        assert expansion.direct_citations[0].target_chunk_id == law_chunk.id
        # 只扩展到 law_ver_id；semantic 边与未发布版本均被排除
        assert expansion.related_version_ids == (law_ver_id,)

    run_with_database(tmp_path, scenario)


def test_graph_hybrid_registered_in_pipeline_registry():
    from tests.test_pipelines import make_registry

    fakes = make_registry()
    assert fakes.registry.default.name == STRUCTURED_PIPELINE
    graph_pipe = fakes.registry.get(GRAPH_HYBRID_PIPELINE)
    structured_pipe = fakes.registry.get(STRUCTURED_PIPELINE)
    assert graph_pipe.ingest is structured_pipe.ingest
    assert graph_pipe.unavailable_reason is None


def test_graph_hybrid_preserves_provenance_and_protects_primary_slots():
    from app.schemas.search import SearchResponse

    ver_a, ver_b = uuid4(), uuid4()
    all_scope = frozenset([ver_a, ver_b])
    rel_scope = frozenset([ver_b])
    store = _FakeVectorStore(
        dense_by_scope={
            all_scope: [
                SearchHit(101, 0.95),
                SearchHit(102, 0.90),
                SearchHit(103, 0.88),
                SearchHit(104, 0.86),
                SearchHit(105, 0.84),
            ],
            rel_scope: [SearchHit(201, 0.50), SearchHit(202, 0.45)],
        },
        keyword_by_scope={
            all_scope: [
                SearchHit(101, 10.0),
                SearchHit(102, 9.5),
                SearchHit(103, 9.0),
                SearchHit(104, 8.5),
                SearchHit(105, 8.0),
            ],
            rel_scope: [],
        },
    )
    retriever = GraphHybridRetriever(_CountingEmbedding(), store)

    async def lookup(seed_ids, allowed_version_ids):
        # 102 同时在主召回和直接援引中命中（应去重并标为 primary+graph），
        # 301 为新直接援引（应保底并保留 relation_type / seed_chunk_id），
        # ver_b 提供补充召回（分值低于主召回 103/104/105，不应挤掉高分主召回）
        return GraphExpansion(
            direct_citations=(
                DirectCitationHit(
                    seed_chunk_id=101, target_chunk_id=102, relation_type="cites"
                ),
                DirectCitationHit(
                    seed_chunk_id=101, target_chunk_id=301, relation_type="based_on"
                ),
            ),
            related_version_ids=(ver_b,),
        )

    hits = asyncio.run(
        retriever.retrieve(
            "资本充足率多条要求",
            version_ids=[ver_a, ver_b],
            limit=5,
            graph_lookup=lookup,
        )
    )
    ids = [h.chunk_id for h in hits]
    assert len(ids) == len(set(ids)) == 5
    by_id = {h.chunk_id: h for h in hits}
    assert by_id[102].retrieval_source == "primary+graph"
    assert by_id[102].relation_type == "cites"
    assert by_id[102].seed_chunk_id == 101
    assert 301 in by_id
    assert by_id[301].retrieval_source == "graph_direct_citation"
    assert by_id[301].relation_type == "based_on"
    assert by_id[301].seed_chunk_id == 101
    # 低分补充图谱 201/202 不应把高分主召回 103/104 挤掉
    assert 103 in by_id
    assert 104 in by_id

    # 旧缓存响应缺少 retrieval_source / relation_type / seed_chunk_id 时保持兼容
    legacy_json = (
        '{"query":"q","pipeline":"graph-hybrid","results":[{"chunk_id":1,"score":0.5,'
        '"dense_rank":1,"dense_score":0.9,"keyword_rank":1,"keyword_score":5.0,'
        '"document":{"id":"' + str(uuid4()) + '","title":"办法","issuer":"监管"},'
        '"version":{"id":"' + str(uuid4()) + '","document_number":"","version_note":"",'
        '"published_date":null,"effective_date":null,"validity_status":"effective","source_url":""},'
        '"ordinal":1,"chapter":"","section":"","article":"第一条","heading":"",'
        '"content":"正文","page_start":null,"page_end":null}]}'
    )
    parsed = SearchResponse.model_validate_json(legacy_json)
    assert parsed.results[0].retrieval_source is None
    assert parsed.results[0].relation_type is None
    assert parsed.results[0].seed_chunk_id is None
