"""制度、版本与切片的数据库访问。事务由服务层管理，这里只 flush，不提交。"""

from collections.abc import Sequence
from datetime import date
from typing import Any
from uuid import UUID

from sqlalchemy import Row, Select, and_, delete, func, insert, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.document import (
    Document,
    DocumentChunk,
    DocumentVersion,
    VersionIndex,
    content_digest,
)
from app.rag import DEFAULT_INGEST
from app.rag.parsing.models import Chunk


class DocumentRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def add(self, document: Document) -> None:
        self.session.add(document)
        await self.session.flush()

    async def get(
        self, document_id: UUID, *, for_update: bool = False
    ) -> Document | None:
        return await self.session.get(
            Document, document_id, populate_existing=True, with_for_update=for_update
        )

    async def list_id_titles(self) -> list[tuple[UUID, str]]:
        """返回全部制度的 (id, title)，用于跨来源规范化标题查重。"""
        rows = (
            await self.session.execute(
                select(Document.id, Document.title).order_by(Document.created_at.asc())
            )
        ).all()
        return [(row[0], row[1]) for row in rows]

    async def list_ingested_title_metadata(
        self,
    ) -> list[tuple[UUID, str, str | None, str | None, date | None, date | None]]:
        """返回已有版本的制度标题与版本年份元数据，用于增量采集自动跳过已入库制度。"""
        rows = (
            await self.session.execute(
                select(
                    Document.id,
                    Document.title,
                    DocumentVersion.file_name,
                    DocumentVersion.document_number,
                    DocumentVersion.published_date,
                    DocumentVersion.effective_date,
                ).join(DocumentVersion, DocumentVersion.document_id == Document.id)
            )
        ).all()
        return [(r[0], r[1], r[2], r[3], r[4], r[5]) for r in rows]

    async def list_page(
        self,
        *,
        q: str | None,
        published: bool | None,
        category: str | None = None,
        tag: str | None = None,
        offset: int,
        limit: int,
    ) -> tuple[list[Document], int]:
        """按最近更新排序；q 按字面匹配标题、发文机构或外部 ID。"""
        filters = []
        if q:
            filters.append(
                or_(
                    Document.title.contains(q, autoescape=True),
                    Document.issuer.contains(q, autoescape=True),
                    Document.external_id.contains(q, autoescape=True),
                )
            )
        if category:
            filters.append(Document.category == category)
        if published is not None:
            has_published = (
                select(DocumentVersion.id)
                .where(
                    DocumentVersion.document_id == Document.id,
                    DocumentVersion.status == "published",
                )
                .exists()
            )
            filters.append(has_published if published else ~has_published)
        if tag:
            needle = tag.strip().casefold()
            candidates = list(
                await self.session.scalars(
                    select(Document)
                    .where(*filters)
                    .order_by(Document.updated_at.desc(), Document.id)
                )
            )
            matched = [
                doc
                for doc in candidates
                if any(t.casefold() == needle for t in (doc.tags or ()))
            ]
            return matched[offset : offset + limit], len(matched)
        total = await self.session.scalar(
            select(func.count()).select_from(Document).where(*filters)
        )
        documents = await self.session.scalars(
            select(Document)
            .where(*filters)
            .order_by(Document.updated_at.desc(), Document.id)
            .offset(offset)
            .limit(limit)
        )
        return list(documents), int(total or 0)


class DocumentVersionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def add(self, version: DocumentVersion) -> None:
        self.session.add(version)
        await self.session.flush()

    async def get(
        self, version_id: UUID, *, for_update: bool = False
    ) -> DocumentVersion | None:
        """状态变更前用 for_update 锁定版本行，串行化同一版本的并发操作。"""
        return await self.session.get(
            DocumentVersion,
            version_id,
            populate_existing=True,
            with_for_update=for_update,
        )

    async def get_by_sha256(
        self, document_id: UUID, sha256: str
    ) -> DocumentVersion | None:
        return await self.session.scalar(
            select(DocumentVersion).where(
                DocumentVersion.document_id == document_id,
                DocumentVersion.sha256 == sha256,
            )
        )

    async def get_published(
        self, document_id: UUID, *, for_update: bool = False
    ) -> DocumentVersion | None:
        """for_update 时用锁定读取最新已提交的数据，发布替换前必须如此读取。"""
        statement = select(DocumentVersion).where(
            DocumentVersion.document_id == document_id,
            DocumentVersion.status == "published",
        )
        if for_update:
            statement = statement.with_for_update()
        return await self.session.scalar(statement)

    async def published_ids(
        self,
        document_ids: Sequence[UUID] | None = None,
        *,
        ingest: str = DEFAULT_INGEST,
        include_repealed: bool = True,
        include_not_yet_effective: bool = True,
        validity_status: str | None = None,
        as_of: date | None = None,
    ) -> list[UUID]:
        """已发布版本的 ID，可限定在指定制度与时效状态内；检索只在这些版本中进行。

        附加方案只包含该方案索引已就绪的版本；默认方案的就绪状态就是版本状态。
        当 include_not_yet_effective=False 且提供 as_of 时，同时排除 effective_date > as_of 的未来新规；
        当 include_repealed=False 且提供 as_of 时，同时排除 expiry_date <= as_of 的已过失效日制度。
        """
        statement = select(DocumentVersion.id).where(
            DocumentVersion.status == "published"
        )
        if validity_status is not None:
            if validity_status == "not_yet_effective" and as_of is not None:
                statement = statement.where(
                    or_(
                        DocumentVersion.validity_status == "not_yet_effective",
                        and_(
                            DocumentVersion.validity_status != "repealed",
                            DocumentVersion.effective_date.is_not(None),
                            DocumentVersion.effective_date > as_of,
                        ),
                    )
                )
            else:
                statement = statement.where(
                    DocumentVersion.validity_status == validity_status
                )
        else:
            if not include_repealed:
                statement = statement.where(
                    DocumentVersion.validity_status != "repealed"
                )
                if as_of is not None:
                    statement = statement.where(
                        or_(
                            DocumentVersion.expiry_date.is_(None),
                            DocumentVersion.expiry_date > as_of,
                        )
                    )
            if not include_not_yet_effective:
                statement = statement.where(
                    DocumentVersion.validity_status != "not_yet_effective"
                )
                if as_of is not None:
                    statement = statement.where(
                        or_(
                            DocumentVersion.effective_date.is_(None),
                            DocumentVersion.effective_date <= as_of,
                        )
                    )
        if ingest != DEFAULT_INGEST:
            statement = statement.join(
                VersionIndex, VersionIndex.version_id == DocumentVersion.id
            ).where(VersionIndex.ingest == ingest, VersionIndex.status == "ready")
        if document_ids is not None:
            statement = statement.where(DocumentVersion.document_id.in_(document_ids))
        return list(await self.session.scalars(statement))

    async def list_published_with_documents(self) -> list[Row]:
        """列出全部已发布制度及其当前发布版本，按制度最近更新时间倒序。"""
        statement = (
            select(Document, DocumentVersion)
            .join(DocumentVersion, DocumentVersion.document_id == Document.id)
            .where(DocumentVersion.status == "published")
            .order_by(Document.updated_at.desc(), Document.id)
        )
        return list((await self.session.execute(statement)).all())

    async def match_published_reference(
        self,
        reference: str | UUID,
        document_ids: Sequence[UUID] | None,
        *,
        limit: int | None,
    ) -> list[Row]:
        """按制度 ID、登记标题或文号精确定位可见版本。"""
        if isinstance(reference, UUID):
            match = Document.id == reference
        else:
            match = or_(
                Document.title == reference,
                DocumentVersion.document_number == reference,
            )
        statement = (
            select(
                Document.id.label("document_id"),
                Document.title,
                DocumentVersion.id.label("version_id"),
                DocumentVersion.document_number,
            )
            .join(DocumentVersion, DocumentVersion.document_id == Document.id)
            .where(DocumentVersion.status == "published", match)
            .order_by(Document.title, Document.id)
            .limit(limit)
        )
        if document_ids is not None:
            statement = statement.where(Document.id.in_(document_ids))
        return list((await self.session.execute(statement)).all())

    async def published_with_document(self, version_ids: Sequence[UUID]) -> list[Row]:
        """返回可见的 (版本, 制度)，刷新可能在模型生成期间更新过的时效。"""
        if not version_ids:
            return []
        statement = (
            select(DocumentVersion, Document)
            .join(Document, Document.id == DocumentVersion.document_id)
            .where(
                DocumentVersion.id.in_(version_ids),
                DocumentVersion.status == "published",
            )
            .execution_options(populate_existing=True)
        )
        return list((await self.session.execute(statement)).all())

    async def list_for_documents(
        self, document_ids: Sequence[UUID]
    ) -> list[DocumentVersion]:
        """多个制度的全部版本，按创建时间从新到旧；用于列表页汇总。"""
        if not document_ids:
            return []
        versions = await self.session.scalars(
            select(DocumentVersion)
            .where(DocumentVersion.document_id.in_(document_ids))
            .order_by(DocumentVersion.created_at.desc(), DocumentVersion.id)
        )
        return list(versions)

    async def list_for_document(
        self, document_id: UUID, *, for_update: bool = False
    ) -> list[DocumentVersion]:
        """按创建时间从新到旧，时间相同时按 ID 稳定排序；加锁时按 ID 排序避免死锁。"""
        statement = select(DocumentVersion).where(
            DocumentVersion.document_id == document_id
        )
        if for_update:
            statement = statement.order_by(DocumentVersion.id).with_for_update()
        else:
            statement = statement.order_by(
                DocumentVersion.created_at.desc(), DocumentVersion.id
            )
        versions = await self.session.scalars(statement)
        return list(versions)


def chunk_row(
    chunk: Chunk,
    version: DocumentVersion,
    *,
    ingest: str = DEFAULT_INGEST,
) -> dict[str, Any]:
    """把解析结果中的切片转换为 document_chunks 的一行。"""
    return {
        "version_id": version.id,
        "document_id": version.document_id,
        "ingest": ingest,
        "ordinal": chunk.ordinal,
        "chapter": chunk.chapter,
        "section": chunk.section,
        "article": chunk.article,
        "heading": chunk.heading,
        "part": chunk.part,
        "part_count": chunk.part_count,
        "content": chunk.content,
        "content_sha256": content_digest(chunk.content),
        "page_start": chunk.page_start,
        "page_end": chunk.page_end,
        "sources": list(chunk.sources),
        "bbox": getattr(chunk, "bbox", None),
        "modality": getattr(chunk, "modality", None),
    }


class VersionIndexRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get(
        self, version_id: UUID, ingest: str, *, for_update: bool = False
    ) -> VersionIndex | None:
        return await self.session.get(
            VersionIndex,
            (version_id, ingest),
            populate_existing=True,
            with_for_update=for_update,
        )

    async def ensure(self, version_id: UUID, ingest: str) -> VersionIndex:
        """取得并锁定索引记录，不存在时创建。调用方应已锁定版本行。"""
        index = await self.get(version_id, ingest, for_update=True)
        if index is None:
            index = VersionIndex(version_id=version_id, ingest=ingest)
            self.session.add(index)
            await self.session.flush()
        return index

    async def list_for_version(self, version_id: UUID) -> list[VersionIndex]:
        indexes = await self.session.scalars(
            select(VersionIndex).where(VersionIndex.version_id == version_id)
        )
        return list(indexes)


class DocumentChunkRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_for_version(
        self,
        version_id: UUID,
        chunk_id: int,
        *,
        ingest: str = DEFAULT_INGEST,
    ) -> DocumentChunk | None:
        result = await self.session.execute(
            select(DocumentChunk).where(
                DocumentChunk.id == chunk_id,
                DocumentChunk.version_id == version_id,
                DocumentChunk.ingest == ingest,
            )
        )
        return result.scalar_one_or_none()

    async def replace_for_version(
        self,
        version: DocumentVersion,
        chunks: Sequence[Chunk],
        *,
        ingest: str = DEFAULT_INGEST,
    ) -> int:
        """删除版本在该入库方案下的切片后整体写入；默认方案同步 chunk_count。

        与版本状态更新放在同一事务中：重新解析失败时整体回滚，不会留下新旧混合的切片。
        """
        await self.session.execute(
            delete(DocumentChunk).where(
                DocumentChunk.version_id == version.id, DocumentChunk.ingest == ingest
            )
        )
        rows = [chunk_row(chunk, version, ingest=ingest) for chunk in chunks]
        if rows:
            # 不取回自增主键，MySQL 可批量执行；逐个添加 ORM 对象会每行一次往返
            await self.session.execute(insert(DocumentChunk), rows)
        if ingest == DEFAULT_INGEST:
            version.chunk_count = len(rows)
        await self.session.flush()
        return len(rows)

    def _published_chunks(
        self, chunk_ids: Sequence[int]
    ) -> Select[tuple[DocumentChunk, DocumentVersion, Document]]:
        return (
            select(DocumentChunk, DocumentVersion, Document)
            .join(DocumentVersion, DocumentVersion.id == DocumentChunk.version_id)
            .join(Document, Document.id == DocumentChunk.document_id)
            .where(
                DocumentChunk.id.in_(chunk_ids),
                DocumentVersion.status == "published",
            )
        )

    async def published_with_context(self, chunk_ids: Sequence[int]) -> list[Row]:
        """返回 (切片, 版本, 制度)，只含仍处于已发布版本的切片；顺序不保证。"""
        if not chunk_ids:
            return []
        result = await self.session.execute(self._published_chunks(chunk_ids))
        return list(result.all())

    async def article_locations(self, version_id: UUID) -> list[Row]:
        """读取条号及定位字段，供规范化匹配。正文按命中的切片单独读取。"""
        statement = (
            select(
                DocumentChunk.id,
                DocumentChunk.article,
                DocumentChunk.ordinal,
                DocumentChunk.chapter,
                DocumentChunk.section,
                DocumentChunk.heading,
                DocumentChunk.part,
                DocumentChunk.part_count,
            )
            .where(
                DocumentChunk.version_id == version_id,
                DocumentChunk.ingest == DEFAULT_INGEST,
                DocumentChunk.article != "",
            )
            .order_by(DocumentChunk.ordinal)
        )
        return list((await self.session.execute(statement)).all())

    async def all_for_version(
        self, version_id: UUID, *, ingest: str = DEFAULT_INGEST
    ) -> list[DocumentChunk]:
        """版本在该入库方案下的全部切片，按顺序；供向量化使用。"""
        chunks = await self.session.scalars(
            select(DocumentChunk)
            .where(
                DocumentChunk.version_id == version_id, DocumentChunk.ingest == ingest
            )
            .order_by(DocumentChunk.ordinal)
        )
        return list(chunks)

    async def ids_on_pages(
        self, ingest: str, pages: Sequence[tuple[UUID, int]]
    ) -> list[tuple[int, UUID, int]]:
        """这些页上的切片 (切片 ID, 版本, 页码)，供页级命中展开为切片。"""
        if not pages:
            return []
        wanted = set(pages)
        result = await self.session.execute(
            select(
                DocumentChunk.id, DocumentChunk.version_id, DocumentChunk.page_start
            ).where(
                DocumentChunk.ingest == ingest,
                DocumentChunk.version_id.in_({version for version, _ in wanted}),
                DocumentChunk.page_start.in_({page for _, page in wanted}),
            )
        )
        return [
            (chunk_id, version_id, page)
            for chunk_id, version_id, page in result.all()
            if (version_id, page) in wanted
        ]

    async def list_for_version(
        self,
        version_id: UUID,
        *,
        offset: int,
        limit: int,
        q: str | None = None,
    ) -> tuple[list[DocumentChunk], int]:
        # 校验页与制度库对照的是默认方案的切片
        filters = [
            DocumentChunk.version_id == version_id,
            DocumentChunk.ingest == DEFAULT_INGEST,
        ]
        if q:
            filters.append(
                or_(
                    DocumentChunk.article.contains(q, autoescape=True),
                    DocumentChunk.heading.contains(q, autoescape=True),
                    DocumentChunk.chapter.contains(q, autoescape=True),
                    DocumentChunk.content.contains(q, autoescape=True),
                )
            )
        total = await self.session.scalar(
            select(func.count()).select_from(DocumentChunk).where(*filters)
        )
        chunks = await self.session.scalars(
            select(DocumentChunk)
            .where(*filters)
            .order_by(DocumentChunk.ordinal)
            .offset(offset)
            .limit(limit)
        )
        return list(chunks), int(total or 0)
