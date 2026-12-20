import asyncio
from datetime import date
from uuid import uuid4

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.agent import articles
from app.agent.context import ChatContext
from app.db.base import Base
from app.models.document import Document, DocumentChunk, DocumentVersion
from app.rag import DEFAULT_INGEST


async def _seed_db(n_articles: int = 80):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    SessionLocal = async_sessionmaker(engine, expire_on_commit=False)
    doc_id, ver_id = uuid4(), uuid4()
    async with SessionLocal() as session:
        async with session.begin():
            session.add_all(
                [
                    Document(id=doc_id, title="测试办法", issuer="总局", category="银行业"),
                    DocumentVersion(
                        id=ver_id,
                        document_id=doc_id,
                        file_name="t.pdf",
                        file_type="pdf",
                        size_bytes=100,
                        object_key="docs/t.pdf",
                        parse_options={},
                        sha256="a" * 64,
                        status="published",
                        validity_status="effective",
                        document_number="2024年第1号",
                        version_note="2024年版",
                        effective_date=date(2024, 1, 1),
                        published_date=date(2024, 1, 1),
                    ),
                ]
            )
            await session.flush()
            session.add_all(
                [
                    DocumentChunk(
                        version_id=ver_id,
                        document_id=doc_id,
                        ingest=DEFAULT_INGEST,
                        external_id=f"c-{i}",
                        ordinal=i,
                        part=1,
                        part_count=1,
                        chapter="第一章",
                        section="第一节",
                        article=f"第{articles._int_to_chinese(i)}条",
                        heading=f"第{articles._int_to_chinese(i)}条",
                        content=f"第{articles._int_to_chinese(i)}条 规定参照第十条。",
                        content_sha256=f"{i:064x}",
                        page_start=i,
                        page_end=i,
                        modality="text",
                        sources=[],
                    )
                    for i in range(1, n_articles + 1)
                ]
            )
    return engine, SessionLocal


def test_get_basis_articles_parses_each_location_label_once(monkeypatch):
    async def run():
        engine, SessionLocal = await _seed_db(80)
        calls = 0
        real_al = articles.article_label

        def counted(text):
            nonlocal calls
            calls += 1
            return real_al(text)

        monkeypatch.setattr(articles, "article_label", counted)
        try:
            async with SessionLocal() as session:
                reqs = [
                    articles.ArticleArguments(document="测试办法", article=a)
                    for a in ("第十条", "第十一条", "第十二条", "第十三条")
                ]
                calls = 0
                ctx = ChatContext(as_of=date(2025, 1, 1))
                res = await articles.get_basis_articles(reqs, None, session, ctx)
                assert len(res) == 4
                assert all("error" not in r for r in res)
                assert len(ctx.article_hits) == 4
                assert calls == 80
        finally:
            await engine.dispose()

    asyncio.run(run())


def test_get_article_with_related_parses_each_location_label_once(monkeypatch):
    async def run():
        engine, SessionLocal = await _seed_db(80)
        calls = 0
        real_al = articles.article_label

        def counted(text):
            nonlocal calls
            calls += 1
            return real_al(text)

        monkeypatch.setattr(articles, "article_label", counted)
        try:
            async with SessionLocal() as session:
                req = articles.ArticleArguments(
                    document="测试办法", article="第十条", include_related=True
                )
                calls = 0
                ctx = ChatContext(as_of=date(2025, 1, 1))
                res = await articles.get_article(req, None, session, ctx)
                assert "error" not in res
                assert res["evidence"][0]["article"] == "第十条"
                # 80 locations + <=5 cross-ref / related normalizations (vs 240+ before)
                assert calls <= 90
        finally:
            await engine.dispose()

    asyncio.run(run())
