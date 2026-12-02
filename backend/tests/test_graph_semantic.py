"""语义相近关系：互为近邻、达到阈值才连边，条文已写明的不重复，复核结论保留。"""

import re
from uuid import UUID

from sqlalchemy import select

from app.core.config import VectorStoreSettings
from app.models import DocumentChunk, DocumentRelation, DocumentVersion
from app.rag.indexing import MilvusVectorStore, VectorRecord
from app.services.graph_build import build_version_relations
from app.services.graph_semantic import (
    SemanticOptions,
    _centroid,
    _sample,
    build_semantic_relations,
)
from tests.test_graph_build import add_document
from tests.worker_support import MemoryVectorStore, run_with_database

OPTIONS = SemanticOptions(neighbors=5, min_similarity=0.8)


async def add_with_vectors(
    env, store, title, vector, *, status="published", chunks=None, document_id=None
):
    async with env.sessions() as session, session.begin():
        document, version = await add_document(
            session,
            title,
            status=status,
            chunks=chunks or [f"第{n}条 {title}的内容" for n in range(1, 4)],
            document_id=document_id,
        )
        chunk_ids = list(
            await session.scalars(
                select(DocumentChunk.id)
                .where(DocumentChunk.version_id == version.id)
                .order_by(DocumentChunk.ordinal)
            )
        )
    store.upsert(
        [
            VectorRecord(chunk_id, document.id, version.id, title, vector)
            for chunk_id in chunk_ids
        ]
    )
    return document, version


async def semantic_rows(env):
    async with env.sessions() as session:
        rows = await session.scalars(
            select(DocumentRelation).where(DocumentRelation.method == "semantic")
        )
        return rows.all()


def titles_of(rows, documents):
    names = {document.id: document.title for document in documents}
    return {
        frozenset((names[row.source_document_id], names[row.target_document_id]))
        for row in rows
    }


def test_documents_with_close_contents_are_linked_once_per_pair(tmp_path):
    async def scenario(env):
        store = MemoryVectorStore()
        a, _ = await add_with_vectors(env, store, "甲办法", [1.0, 0.0, 0.0, 0.0])
        b, _ = await add_with_vectors(env, store, "乙办法", [0.95, 0.31, 0.0, 0.0])
        c, _ = await add_with_vectors(env, store, "丙办法", [0.0, 1.0, 0.0, 0.0])
        d, _ = await add_with_vectors(env, store, "丁办法", [0.1, 0.99, 0.0, 0.0])
        e, _ = await add_with_vectors(env, store, "戊办法", [0.0, 0.0, 1.0, 0.0])

        result = await build_semantic_relations(env.sessions, store, OPTIONS)
        rows = await semantic_rows(env)

        assert (result.documents, result.pairs, result.written) == (5, 2, 2)
        assert titles_of(rows, [a, b, c, d, e]) == {
            frozenset({"甲办法", "乙办法"}),
            frozenset({"丙办法", "丁办法"}),
        }
        for row in rows:
            assert (row.relation_type, row.method, row.review_status) == (
                "related",
                "semantic",
                "auto",
            )
            assert 80 <= row.confidence <= 99
            # 一对只写一行，来源取 ID 较小的一方
            assert str(row.source_document_id) < str(row.target_document_id)
            assert "相似度" in row.excerpt

    run_with_database(tmp_path, scenario)


def test_only_mutual_neighbours_are_linked(tmp_path):
    async def scenario(env):
        store = MemoryVectorStore()
        a, _ = await add_with_vectors(env, store, "甲办法", [1.0, 0.0, 0.0, 0.0])
        b, _ = await add_with_vectors(env, store, "乙办法", [0.9, 0.436, 0.0, 0.0])
        x, _ = await add_with_vectors(env, store, "丙办法", [0.99, 0.14, 0.0, 0.0])

        await build_semantic_relations(
            env.sessions, store, SemanticOptions(neighbors=1, min_similarity=0.8)
        )
        # 甲和乙的第一近邻都是丙，但丙的第一近邻是甲：乙不是丙的近邻，不连
        assert titles_of(await semantic_rows(env), [a, b, x]) == {
            frozenset({"甲办法", "丙办法"})
        }

    run_with_database(tmp_path, scenario)


def test_similarity_below_the_threshold_is_not_linked(tmp_path):
    async def scenario(env):
        store = MemoryVectorStore()
        await add_with_vectors(env, store, "甲办法", [1.0, 0.0, 0.0, 0.0])
        await add_with_vectors(env, store, "乙办法", [0.7, 0.71, 0.0, 0.0])

        result = await build_semantic_relations(env.sessions, store, OPTIONS)
        assert (result.pairs, result.written) == (0, 0)

    run_with_database(tmp_path, scenario)


def test_a_pair_already_related_by_the_text_is_not_inferred_again(tmp_path):
    async def scenario(env):
        store = MemoryVectorStore()
        # 丙、丁内容相近，而且丙的条文里已经写明引用了丁
        _, citing = await add_with_vectors(
            env,
            store,
            "丙办法",
            [0.99, 0.1, 0.0, 0.0],
            chunks=["第一条 依照《丁办法》执行。"] * 3,
        )
        await add_with_vectors(env, store, "丁办法", [1.0, 0.0, 0.0, 0.0])
        async with env.sessions() as session, session.begin():
            await build_version_relations(session, citing.id)

        result = await build_semantic_relations(env.sessions, store, OPTIONS)
        assert (result.pairs, result.already_related, result.written) == (1, 1, 0)
        assert await semantic_rows(env) == []

    run_with_database(tmp_path, scenario)


async def chunks_of(session, document_id):
    version_id = await session.scalar(
        select(DocumentVersion.id).where(DocumentVersion.document_id == document_id)
    )
    ids = list(
        await session.scalars(
            select(DocumentChunk.id)
            .where(DocumentChunk.version_id == version_id)
            .order_by(DocumentChunk.ordinal)
        )
    )
    return version_id, ids


def test_unpublished_documents_are_not_compared(tmp_path):
    async def scenario(env):
        store = MemoryVectorStore()
        await add_with_vectors(env, store, "甲办法", [1.0, 0.0, 0.0, 0.0])
        await add_with_vectors(
            env, store, "乙办法", [1.0, 0.0, 0.0, 0.0], status="ready"
        )
        result = await build_semantic_relations(env.sessions, store, OPTIONS)
        assert (result.documents, result.pairs) == (1, 0)

    run_with_database(tmp_path, scenario)


def test_rebuilding_is_repeatable_and_keeps_reviewed_decisions(tmp_path):
    async def scenario(env):
        store = MemoryVectorStore()
        await add_with_vectors(env, store, "甲办法", [1.0, 0.0, 0.0, 0.0])
        await add_with_vectors(env, store, "乙办法", [0.95, 0.31, 0.0, 0.0])
        await add_with_vectors(env, store, "丙办法", [0.0, 1.0, 0.0, 0.0])
        await add_with_vectors(env, store, "丁办法", [0.1, 0.99, 0.0, 0.0])

        await build_semantic_relations(env.sessions, store, OPTIONS)
        first = await semantic_rows(env)
        assert len(first) == 2

        # 管理员驳回其中一条、确认另一条
        async with env.sessions() as session, session.begin():
            rows = (
                await session.scalars(
                    select(DocumentRelation)
                    .where(DocumentRelation.method == "semantic")
                    .order_by(DocumentRelation.id)
                )
            ).all()
            rows[0].review_status = "rejected"
            rows[1].review_status = "confirmed"
        rejected_id, confirmed_id = rows[0].id, rows[1].id

        again = await build_semantic_relations(env.sessions, store, OPTIONS)
        rows = await semantic_rows(env)
        # 驳回的不会被重新写入，确认的原样保留，没有产生重复的行
        assert len(rows) == 2 and again.written == 0
        status = {row.id: row.review_status for row in rows}
        assert status == {rejected_id: "rejected", confirmed_id: "confirmed"}

    run_with_database(tmp_path, scenario)


def test_a_relation_that_no_longer_holds_is_dropped(tmp_path):
    async def scenario(env):
        store = MemoryVectorStore()
        a, version_a = await add_with_vectors(
            env, store, "甲办法", [1.0, 0.0, 0.0, 0.0]
        )
        await add_with_vectors(env, store, "乙办法", [0.95, 0.31, 0.0, 0.0])
        await build_semantic_relations(env.sessions, store, OPTIONS)
        assert len(await semantic_rows(env)) == 1

        # 甲的内容变了，不再与乙相近
        async with env.sessions() as session:
            _, chunk_ids = await chunks_of(session, a.id)
        store.upsert(
            [
                VectorRecord(i, a.id, version_a.id, "甲", [0.0, 0.0, 0.0, 1.0])
                for i in chunk_ids
            ]
        )
        await build_semantic_relations(env.sessions, store, OPTIONS)
        assert await semantic_rows(env) == []

    run_with_database(tmp_path, scenario)


def test_the_centroid_is_the_normalised_mean_and_sampling_keeps_both_ends():
    assert _centroid([]) is None
    assert _centroid([[0.0, 0.0]]) is None
    assert _centroid([[3.0, 0.0], [1.0, 0.0]]) == [1.0, 0.0]
    centroid = _centroid([[1.0, 0.0], [0.0, 1.0]])
    assert centroid is not None and abs(sum(v * v for v in centroid) - 1) < 1e-9

    items = list(range(100))
    assert _sample(items, 200) == items
    sampled = _sample(items, 10)
    assert len(sampled) == 10 and sampled[0] == 0 and sampled[-1] == 99


class VectorClient:
    """只实现 fetch_vectors 用到的两个调用：按过滤表达式里的切片 ID 返回向量。"""

    def __init__(self, stored, *, exists=True):
        self.stored = stored
        self.exists = exists
        self.filters = []

    def has_collection(self, name):
        return self.exists

    def query(self, collection, *, filter, output_fields, consistency_level):
        assert output_fields == ["chunk_id", "dense"] and consistency_level == "Strong"
        self.filters.append(filter)
        wanted = {int(n) for n in re.findall(r"\d+", filter)}
        return [
            {"chunk_id": chunk_id, "dense": vector}
            for chunk_id, vector in self.stored.items()
            if chunk_id in wanted
        ]


def milvus(client):
    return MilvusVectorStore(
        VectorStoreSettings(_env_file=None, milvus_collection_prefix="test"),
        model="text-embedding-v4",
        dimension=2,
        client_factory=lambda: client,
    )


def test_vectors_are_fetched_in_batches_and_missing_chunks_are_left_out():
    client = VectorClient({n: [float(n), 1.0] for n in range(0, 450, 2)})
    found = milvus(client).fetch_vectors(list(range(450)))

    assert len(client.filters) == 3  # 450 个 ID 分成每批 200 个
    assert set(found) == set(range(0, 450, 2))
    assert found[10] == [10.0, 1.0]
    assert all(f.startswith("chunk_id in [") for f in client.filters)


def test_fetching_from_a_collection_that_does_not_exist_yields_nothing():
    client = VectorClient({1: [1.0, 0.0]}, exists=False)
    assert milvus(client).fetch_vectors([1, 2]) == {}
    assert client.filters == []


def test_two_neighbours_with_the_same_normalised_title_yield_one_relation(tmp_path):
    """真实库里“关于印发《乙办法》的通知”与“乙办法”规范化后是同一个名字。

    它们同时是甲的近邻时只能保留一行（来源版本与对方名称在库里是唯一的），
    留下相似度更高的那个，而不是写入失败。
    """

    async def scenario(env):
        store = MemoryVectorStore()
        a, _ = await add_with_vectors(
            env, store, "甲办法", [1.0, 0.0, 0.0, 0.0], document_id=UUID(int=1)
        )
        notice, _ = await add_with_vectors(
            env,
            store,
            "国家金融监督管理总局关于印发《乙办法》的通知",
            [0.99, 0.14, 0.0, 0.0],
        )
        await add_with_vectors(env, store, "乙办法", [0.95, 0.31, 0.0, 0.0])

        result = await build_semantic_relations(env.sessions, store, OPTIONS)
        rows = await semantic_rows(env)

        assert result.pairs >= 2
        pairs_with_a = [
            row
            for row in rows
            if a.id in (row.source_document_id, row.target_document_id)
        ]
        assert len(pairs_with_a) == 1
        other = (
            pairs_with_a[0].target_document_id
            if pairs_with_a[0].source_document_id == a.id
            else pairs_with_a[0].source_document_id
        )
        assert other == notice.id  # 与甲更相近的那一个

    run_with_database(tmp_path, scenario)


def test_identical_titles_are_duplicates_and_are_not_reported_as_related(tmp_path):
    async def scenario(env):
        store = MemoryVectorStore()
        # 关系的来源取 ID 较小的一方；固定 ID，让两份“甲办法”都在乙办法之前，结果才是确定的
        # （乙办法若排在前面，两份同名的甲办法对它来说是同一个名称，只能留下一行）
        first, _ = await add_with_vectors(
            env, store, "甲办法", [1.0, 0.0, 0.0, 0.0], document_id=UUID(int=1)
        )
        second, _ = await add_with_vectors(
            env, store, "甲办法", [1.0, 0.0, 0.0, 0.0], document_id=UUID(int=2)
        )
        other, _ = await add_with_vectors(
            env, store, "乙办法", [0.9, 0.3, 0.0, 0.0], document_id=UUID(int=3)
        )

        result = await build_semantic_relations(env.sessions, store, OPTIONS)
        rows = await semantic_rows(env)

        # 两份“甲办法”互为近邻，但那是同一份文件的两份拷贝，不连边；
        # 它们各自与乙办法相近仍然成立
        assert (result.duplicates, result.written) == (1, 2)
        linked = {
            frozenset((row.source_document_id, row.target_document_id)) for row in rows
        }
        assert linked == {
            frozenset((first.id, other.id)),
            frozenset((second.id, other.id)),
        }

    run_with_database(tmp_path, scenario)
