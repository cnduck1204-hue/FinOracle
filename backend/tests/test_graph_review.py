"""关系的提及明细与复核状态：重建、重新解析时哪些保留、哪些作废。"""

from sqlalchemy import select

from app.graph import REPEALS, ChunkText, canonical_key, extract_relations
from app.models import (
    DocumentChunk,
    DocumentRelation,
    ImportJob,
    RelationMention,
)
from app.repositories.graph import GraphRepository
from app.services.graph_build import build_version_relations
from tests.test_graph_build import (
    REGULATION,
    add_document,
    make_worker,
    relations_of,
)
from tests.worker_support import run_with_database, seed


def extract(text: str):
    return extract_relations([ChunkText(1, text)], own_title="甲办法")


def test_every_mention_is_kept_with_its_chunk_and_the_article_it_cites():
    [relation] = extract_relations(
        [
            ChunkText(11, "第一条 依照《乙办法》第三条办理。"),
            ChunkText(12, "第二条 参见《乙办法》。第三条 《乙办法》同时废止。"),
        ],
        own_title="甲办法",
    )
    assert (relation.relation_type, relation.mentions) == (REPEALS, 3)
    assert [(o.chunk_id, o.relation_type, o.article) for o in relation.occurrences] == [
        (11, "cites", "第三条"),
        (12, "cites", None),
        (12, "repeals", None),
    ]
    assert "同时废止" in relation.occurrences[-1].excerpt


def test_the_occurrence_list_is_capped_but_the_mention_count_is_not():
    [relation] = extract("参见《乙管理办法》。" * 30)
    assert relation.mentions == 30
    assert len(relation.occurrences) == 20


async def mentions_of(env, relation_id):
    async with env.sessions() as session:
        rows = await session.scalars(
            select(RelationMention)
            .where(RelationMention.relation_id == relation_id)
            .order_by(RelationMention.ordinal)
        )
        return rows.all()


async def decide(env, version_id, key, status):
    async with env.sessions() as session, session.begin():
        row = await session.scalar(
            select(DocumentRelation).where(
                DocumentRelation.source_version_id == version_id,
                DocumentRelation.target_key == key,
            )
        )
        row.review_status = status


def test_mentions_are_stored_with_their_chunk_and_cited_article(tmp_path):
    async def scenario(env):
        async with env.sessions() as session, session.begin():
            _, version = await add_document(
                session,
                "甲办法",
                chunks=[
                    "第一条 依照《乙管理办法》第三条办理。",
                    "第二条 《乙管理办法》同时废止。",
                ],
            )
            await build_version_relations(session, version.id)
        relation = (await relations_of(env, version.id))["乙管理办法"]
        mentions = await mentions_of(env, relation.id)
        assert [(m.relation_type, m.cited_article) for m in mentions] == [
            ("cites", "第三条"),
            ("repeals", None),
        ]
        assert mentions[0].chunk_id != mentions[1].chunk_id
        assert relation.mentions == 2

    run_with_database(tmp_path, scenario)


def test_rebuilding_keeps_admin_decisions_but_refreshes_their_evidence(tmp_path):
    async def scenario(env):
        async with env.sessions() as session, session.begin():
            _, version = await add_document(
                session, "甲办法", chunks=["第一条 依照《乙管理办法》执行。"]
            )
            await build_version_relations(session, version.id)
        await decide(env, version.id, "乙管理办法", "confirmed")

        async with env.sessions() as session, session.begin():
            chunk = await session.scalar(
                select(DocumentChunk).where(DocumentChunk.version_id == version.id)
            )
            chunk.content = (
                "第一条 参见《乙管理办法》第九条，并依照《乙管理办法》执行。"
            )
            await build_version_relations(session, version.id)

        found = await relations_of(env, version.id)
        relation = found["乙管理办法"]
        # 结论保留，证据按新条文刷新，没有产生重复的行
        assert relation.review_status == "confirmed"
        assert relation.mentions == 2
        assert "第九条" in relation.excerpt
        assert len(found) == 1
        assert [m.cited_article for m in await mentions_of(env, relation.id)] == [
            "第九条",
            None,
        ]

    run_with_database(tmp_path, scenario)


def test_a_rejected_relation_stays_as_a_tombstone_across_rebuilds(tmp_path):
    async def scenario(env):
        async with env.sessions() as session, session.begin():
            _, version = await add_document(
                session, "甲办法", chunks=["第一条 依照《乙管理办法》执行。"]
            )
            await build_version_relations(session, version.id)
        await decide(env, version.id, "乙管理办法", "rejected")

        for _ in range(2):
            async with env.sessions() as session, session.begin():
                await build_version_relations(session, version.id)
        found = await relations_of(env, version.id)
        assert [(k, r.review_status) for k, r in found.items()] == [
            ("乙管理办法", "rejected")
        ]

    run_with_database(tmp_path, scenario)


def test_manual_relations_survive_rebuilds(tmp_path):
    async def scenario(env):
        async with env.sessions() as session, session.begin():
            document, version = await add_document(
                session, "甲办法", chunks=["第一条 本办法适用于金融机构。"]
            )
            target, _ = await add_document(session, "丙办法")
            session.add(
                DocumentRelation(
                    source_version_id=version.id,
                    source_document_id=document.id,
                    target_document_id=target.id,
                    target_title="丙办法",
                    target_key=canonical_key("丙办法"),
                    relation_type="amends",
                    method="manual",
                    confidence=100,
                    review_status="confirmed",
                )
            )
        async with env.sessions() as session, session.begin():
            await build_version_relations(session, version.id)
        found = await relations_of(env, version.id)
        assert set(found) == {"丙办法"} and found["丙办法"].method == "manual"

    run_with_database(tmp_path, scenario)


def test_an_automatic_semantic_relation_gives_way_to_a_stated_one(tmp_path):
    async def scenario(env):
        async with env.sessions() as session, session.begin():
            document, version = await add_document(
                session, "甲办法", chunks=["第一条 依照《乙管理办法》执行。"]
            )
            near, _ = await add_document(session, "乙管理办法")
            other, _ = await add_document(session, "丙办法")
            for target in (near, other):
                session.add(
                    DocumentRelation(
                        source_version_id=version.id,
                        source_document_id=document.id,
                        target_document_id=target.id,
                        target_title=target.title,
                        target_key=canonical_key(target.title),
                        relation_type="related",
                        method="semantic",
                        confidence=80,
                    )
                )
        async with env.sessions() as session, session.begin():
            await build_version_relations(session, version.id)
        found = await relations_of(env, version.id)
        # 条文里写明了乙：语义边让位；没写的丙仍保留
        assert found["乙管理办法"].method == "rule"
        assert found["丙办法"].method == "semantic"

    run_with_database(tmp_path, scenario)


def test_reparsing_drops_automatic_relations_and_stale_evidence_only(tmp_path):
    async def scenario(env):
        async with env.sessions() as session, session.begin():
            _, version = await add_document(
                session,
                "甲办法",
                chunks=["第一条 依照《乙管理办法》和《丙管理办法》执行。"],
            )
            await build_version_relations(session, version.id)
        await decide(env, version.id, "乙管理办法", "confirmed")

        async with env.sessions() as session, session.begin():
            await GraphRepository(session).reset_for_reparse(version.id)
        found = await relations_of(env, version.id)
        assert set(found) == {"乙管理办法"}
        confirmed = found["乙管理办法"]
        assert (confirmed.review_status, confirmed.evidence_chunk_id) == (
            "confirmed",
            None,
        )
        assert await mentions_of(env, confirmed.id) == []

    run_with_database(tmp_path, scenario)


def test_a_confirmed_relation_survives_reparsing_a_version(tmp_path):
    async def scenario(env):
        ids = await seed(env, content=REGULATION)
        worker = make_worker(env)
        await worker.run_once()
        await decide(env, ids.version_id, "银团贷款业务指引", "confirmed")

        env.storage.objects[ids.key] = REGULATION
        async with env.sessions() as session, session.begin():
            session.add(
                ImportJob(
                    version_id=ids.version_id, kind="parse", run_after=env.clock()
                )
            )
        assert await worker.run_once()

        found = await relations_of(env, ids.version_id)
        assert found["银团贷款业务指引"].review_status == "confirmed"
        # 证据已按重新解析出的切片刷新
        async with env.sessions() as session:
            chunk = await session.get(
                DocumentChunk, found["银团贷款业务指引"].evidence_chunk_id
            )
            assert chunk is not None and chunk.version_id == ids.version_id

    run_with_database(tmp_path, scenario)
