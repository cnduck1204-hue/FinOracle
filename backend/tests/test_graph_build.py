"""关系的构建：抽取、解析目标、回填，以及解析任务对它的接入。"""

from uuid import uuid4

from sqlalchemy import select

from app.core.config import ParsingSettings
from app.models import (
    Document,
    DocumentChunk,
    DocumentRelation,
    DocumentVersion,
    ImportJob,
)
from app.models.document import content_digest
from app.rag.pipelines import structured as parse_worker
from app.services import graph_build
from app.services.graph_build import build_version_relations, rebuild_relations
from app.worker.parse import ParseHandler
from app.worker.runtime import Worker
from tests.worker_support import NO_OCR_OPTIONS, load, run_with_database, seed

SETTINGS = ParsingSettings(_env_file=None)


async def add_document(
    session, title, *, number=None, status="published", chunks=(), document_id=None
):
    document = Document(title=title, **({"id": document_id} if document_id else {}))
    session.add(document)
    await session.flush()
    version = DocumentVersion(
        document_id=document.id,
        status=status,
        document_number=number,
        file_name="办法.txt",
        file_type="txt",
        size_bytes=1,
        sha256=uuid4().hex * 2,
        object_key="k",
        parse_options={},
    )
    session.add(version)
    await session.flush()
    for ordinal, text in enumerate(chunks, 1):
        session.add(
            DocumentChunk(
                version_id=version.id,
                document_id=document.id,
                ordinal=ordinal,
                content=text,
                content_sha256=content_digest(text),
                sources=["text"],
            )
        )
    await session.flush()
    return document, version


async def relations_of(env, version_id):
    async with env.sessions() as session:
        rows = await session.scalars(
            select(DocumentRelation)
            .where(DocumentRelation.source_version_id == version_id)
            .order_by(DocumentRelation.id)
        )
        return {row.target_key: row for row in rows}


def test_build_resolves_targets_by_title_and_number_and_keeps_unknown_laws(tmp_path):
    async def scenario(env):
        async with env.sessions() as session, session.begin():
            titled, _ = await add_document(session, "金融租赁公司管理办法")
            numbered, _ = await add_document(
                session, "银团贷款业务指引", number="银监发〔2011〕85号"
            )
            _, version = await add_document(
                session,
                "金融租赁公司监管评级办法",
                chunks=[
                    "第一条 根据《中华人民共和国银行业监督管理法》"
                    "和《金融租赁公司管理办法》等规定，制定本办法。",
                    "第二条 《旧的银团办法》（银监发〔2011〕85号）同时废止。"
                    "指标见《评价指标表》，另见《金融租赁公司监管评级办法》。",
                ],
            )
            assert await build_version_relations(session, version.id) == 3

        found = await relations_of(env, version.id)
        assert set(found) == {
            "银行业监督管理法",
            "金融租赁公司管理办法",
            "旧的银团办法",
        }
        # 库里没有的法律保留为未收录；表格名与对自身的提及不进入图
        law = found["银行业监督管理法"]
        assert (law.relation_type, law.target_document_id) == ("based_on", None)
        assert found["金融租赁公司管理办法"].target_document_id == titled.id
        # 标题对不上、文号唯一命中
        repeal = found["旧的银团办法"]
        assert (repeal.relation_type, repeal.target_document_id) == (
            "repeals",
            numbered.id,
        )
        assert "同时废止" in repeal.excerpt and repeal.evidence_chunk_id is not None

    run_with_database(tmp_path, scenario)


def test_documents_imported_later_fill_in_earlier_unresolved_relations(tmp_path):
    async def scenario(env):
        async with env.sessions() as session, session.begin():
            _, citing = await add_document(
                session, "甲办法", chunks=["第一条 依照《乙管理办法》执行。"]
            )
            await build_version_relations(session, citing.id)
        assert (await relations_of(env, citing.id))[
            "乙管理办法"
        ].target_document_id is None

        async with env.sessions() as session, session.begin():
            later, version = await add_document(
                session, "乙管理办法", chunks=["第一条 本办法适用于金融机构。"]
            )
            # 被引用的制度解析完成后，指向它的旧关系被回填
            await build_version_relations(session, version.id)
        relation = (await relations_of(env, citing.id))["乙管理办法"]
        assert relation.target_document_id == later.id

    run_with_database(tmp_path, scenario)


def test_rebuilding_replaces_relations_and_is_idempotent(tmp_path):
    async def scenario(env):
        async with env.sessions() as session, session.begin():
            _, version = await add_document(
                session,
                "甲办法",
                chunks=["第一条 依照《乙管理办法》和《丙管理办法》执行。"],
            )
            assert await build_version_relations(session, version.id) == 2
        async with env.sessions() as session, session.begin():
            assert await build_version_relations(session, version.id) == 2
        assert len(await relations_of(env, version.id)) == 2

        async with env.sessions() as session, session.begin():
            chunk = await session.scalar(
                select(DocumentChunk).where(DocumentChunk.version_id == version.id)
            )
            chunk.content = "第一条 依照《乙管理办法》执行。"
            assert await build_version_relations(session, version.id) == 1
        assert set(await relations_of(env, version.id)) == {"乙管理办法"}

    run_with_database(tmp_path, scenario)


def test_an_ambiguous_title_is_not_linked_to_either_document(tmp_path):
    async def scenario(env):
        async with env.sessions() as session, session.begin():
            await add_document(session, "同名管理办法")
            await add_document(session, "同名管理办法")
            _, version = await add_document(
                session, "甲办法", chunks=["第一条 依照《同名管理办法》执行。"]
            )
            await build_version_relations(session, version.id)
        assert (await relations_of(env, version.id))[
            "同名管理办法"
        ].target_document_id is None

    run_with_database(tmp_path, scenario)


def test_deleting_a_version_removes_its_relations(tmp_path):
    async def scenario(env):
        async with env.sessions() as session, session.begin():
            _, version = await add_document(
                session, "甲办法", chunks=["第一条 依照《乙管理办法》执行。"]
            )
            await build_version_relations(session, version.id)
        async with env.sessions() as session, session.begin():
            await session.delete(await session.get(DocumentVersion, version.id))
        assert await relations_of(env, version.id) == {}

    run_with_database(tmp_path, scenario)


REGULATION = (
    "第一章 总则\n\n"
    "第一条 为规范银团贷款，根据《中华人民共和国银行业监督管理法》，制定本办法。\n\n"
    "第二条 《银团贷款业务指引》（银监发〔2011〕85号）同时废止。参见《评价指标表》。\n"
).encode()


def make_worker(env, **options):
    return Worker(
        env.sessions,
        env.storage,
        [ParseHandler(parse_worker.StructuredParser(SETTINGS), **options)],
        worker_id="worker-1",
        heartbeat_seconds=0.05,
        clock=env.clock,
    )


def test_parsing_a_version_builds_its_relations(tmp_path):
    async def scenario(env):
        async with env.sessions() as session, session.begin():
            target, _ = await add_document(
                session, "银团贷款业务指引", number="银监发〔2011〕85号"
            )
        ids = await seed(env, content=REGULATION)
        assert await make_worker(env).run_once()

        version = await load(env, DocumentVersion, ids.version_id)
        assert version.status == "parsed"
        found = await relations_of(env, ids.version_id)
        assert {
            key: (r.relation_type, r.target_document_id) for key, r in found.items()
        } == {
            "银行业监督管理法": ("based_on", None),
            "银团贷款业务指引": ("repeals", target.id),
        }
        # 证据指向保存后的切片
        async with env.sessions() as session:
            chunk = await session.get(
                DocumentChunk, found["银团贷款业务指引"].evidence_chunk_id
            )
            assert chunk.version_id == ids.version_id and chunk.article == "第二条"

    run_with_database(tmp_path, scenario)


def test_reparsing_discards_relations_that_the_new_text_no_longer_has(tmp_path):
    async def scenario(env):
        ids = await seed(env, content=REGULATION)
        worker = make_worker(env)
        await worker.run_once()
        assert len(await relations_of(env, ids.version_id)) == 2

        env.storage.objects[ids.key] = "第一条 本办法适用于金融机构。\n".encode()
        async with env.sessions() as session, session.begin():
            session.add(
                ImportJob(
                    version_id=ids.version_id,
                    kind="parse",
                    run_after=env.clock(),
                )
            )
        assert await worker.run_once()
        assert await relations_of(env, ids.version_id) == {}

    run_with_database(tmp_path, scenario)


def test_a_graph_failure_never_fails_the_parse(tmp_path, monkeypatch):
    async def broken(*args, **kwargs):
        raise RuntimeError("图构建异常")

    monkeypatch.setattr(graph_build, "build_version_relations", broken)

    async def scenario(env):
        ids = await seed(env, content=REGULATION)
        assert await make_worker(env).run_once()

        version = await load(env, DocumentVersion, ids.version_id)
        job = await load(env, ImportJob, ids.job_id)
        assert (version.status, version.chunk_count) == ("parsed", 2)
        assert (job.status, job.error_code) == ("succeeded", None)
        assert await relations_of(env, ids.version_id) == {}

    run_with_database(tmp_path, scenario)


def test_graph_building_can_be_switched_off(tmp_path):
    async def scenario(env):
        ids = await seed(env, content=REGULATION, parse_options=NO_OCR_OPTIONS)
        assert await make_worker(env, build_graph=False).run_once()
        assert await relations_of(env, ids.version_id) == {}

    run_with_database(tmp_path, scenario)


async def seed_for_rebuild(env):
    async with env.sessions() as session, session.begin():
        await add_document(session, "乙管理办法")
        published_doc, _ = await add_document(
            session,
            "甲办法",
            chunks=["第一条 依照《乙管理办法》和《中华人民共和国保险法》执行。"],
        )
        archived_doc, _ = await add_document(
            session,
            "丙办法",
            status="archived",
            chunks=["第一条 《乙管理办法》同时废止。"],
        )
        # 上传中与失败的版本没有可靠的条文，不参与重建
        await add_document(
            session,
            "丁办法",
            status="uploaded",
            chunks=["第一条 依照《乙管理办法》执行。"],
        )
        await add_document(
            session,
            "戊办法",
            status="failed",
            chunks=["第一条 依照《乙管理办法》执行。"],
        )
    return published_doc, archived_doc


def test_rebuild_covers_versions_with_chunks_and_reports_what_is_stored(tmp_path):
    async def scenario(env):
        await seed_for_rebuild(env)
        progress = []
        result = await rebuild_relations(
            env.sessions, on_progress=lambda *args: progress.append(args)
        )

        assert (result.versions, result.relations) == (3, 3)
        assert dict(result.by_type) == {"cites": 2, "repeals": 1}
        # 《中华人民共和国保险法》库里没有；《乙管理办法》两处都解析到了
        assert result.unresolved == 1
        assert [(number, total) for number, total, _, _ in progress] == [
            (1, 3),
            (2, 3),
            (3, 3),
        ]

        # 重复运行结果相同
        again = await rebuild_relations(env.sessions)
        assert (again.relations, dict(again.by_type)) == (3, {"cites": 2, "repeals": 1})

    run_with_database(tmp_path, scenario)


def test_rebuild_can_be_limited_to_published_versions_or_one_document(tmp_path):
    async def scenario(env):
        published_doc, archived_doc = await seed_for_rebuild(env)

        only_published = await rebuild_relations(env.sessions, only_published=True)
        assert (only_published.versions, dict(only_published.by_type)) == (
            2,
            {"cites": 2},
        )

        one = await rebuild_relations(env.sessions, document_id=archived_doc.id)
        assert (one.versions, one.relations) == (1, 1)
        # 汇总统计是整个库的：此前已重建的发布版本的关系仍在
        assert dict(one.by_type) == {"cites": 2, "repeals": 1}

        nothing = await rebuild_relations(env.sessions, document_id=uuid4())
        assert (nothing.versions, nothing.relations) == (0, 0)

    run_with_database(tmp_path, scenario)
