"""解析任务：调用默认方案的解析器，保存切片并更新版本。

成功后版本进入 parsed（待校验），失败时为 failed。结果写入前锁定任务确认归属，切片替换、
版本更新与任务完成在同一事务中提交。
"""

import logging
from collections.abc import Sequence

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import GraphLlmSettings
from app.graph.llm import RelationJudge
from app.graph.llm_extract import LlmMention
from app.models.import_job import ImportJob
from app.rag.models import ParsedUnits, SourceFile
from app.rag.parsing.metadata import extract_document_metadata
from app.rag.pipelines.base import UnitParser
from app.repositories.documents import (
    DocumentChunkRepository,
    DocumentRepository,
    DocumentVersionRepository,
)
from app.repositories.graph import GraphRepository
from app.repositories.import_jobs import ImportJobRepository
from app.services.document_errors import version_not_found
from app.services.graph_build import build_version_relations_quietly
from app.services.graph_llm_extract import document_identity, read_chunks
from app.worker.runtime import JobContext

logger = logging.getLogger(__name__)


class ParseHandler:
    kind = "parse"

    def __init__(
        self,
        parser: UnitParser,
        *,
        auto_approve: bool = False,
        build_graph: bool = True,
        graph_judge: RelationJudge | None = None,
        graph_settings: GraphLlmSettings | None = None,
    ) -> None:
        self.parser = parser
        # 为 True 时，完整解析（没有待 OCR 图片）的版本直接进入向量化，无需人工批准
        self.auto_approve = auto_approve
        # 解析完成后抽取制度关系；失败只记录日志，不影响解析结果
        self.build_graph = build_graph
        # 有它时，抽取关系前先让模型通读条文，补出规则没想到的引用；没有就只用规则
        self.graph_judge = graph_judge
        self.graph_settings = graph_settings or GraphLlmSettings()

    async def run(self, context: JobContext) -> None:
        source = await self._start(context)
        parsed = await self.parser.parse(context, source)
        mentions = await self._read_graph(context, source, parsed)
        await self._save(context, parsed, mentions)

    async def _read_graph(
        self, context: JobContext, source: SourceFile, parsed: ParsedUnits
    ) -> Sequence[LlmMention]:
        """让模型通读条文。要走网络，所以在保存条文的事务之外进行；任何失败都只是少读到一些。"""
        if self.graph_judge is None or not self.build_graph or not parsed.chunks:
            return []
        context.report("graph")
        try:
            title, numbers = await document_identity(
                context.sessions, source.document_id
            )
            read = await read_chunks(
                self.graph_judge,
                source_title=title,
                texts=[chunk.content for chunk in parsed.chunks],
                own_numbers=numbers,
                concurrency=self.graph_settings.graph_llm_concurrency,
                seconds=self.graph_settings.graph_llm_extract_seconds,
            )
        except Exception:
            logger.warning(
                "graph_llm_read_failed: %s", source.version_id, exc_info=True
            )
            return []
        logger.info(
            "graph_llm_read: %s asked %d failed %d mentions %d",
            source.version_id,
            read.asked,
            read.failed,
            len(read.mentions),
        )
        return read.mentions

    async def on_failure(self, session: AsyncSession, context: JobContext) -> None:
        version = await DocumentVersionRepository(session).get(
            context.job.version_id, for_update=True
        )
        if version is not None:
            version.status = "failed"

    async def _start(self, context: JobContext) -> SourceFile:
        async with context.sessions() as session, session.begin():
            await context.lock_job(session)
            version = await DocumentVersionRepository(session).get(
                context.job.version_id, for_update=True
            )
            if version is None:
                raise version_not_found()
            version.status = "parsing"
            return SourceFile(
                document_id=version.document_id,
                version_id=version.id,
                object_key=version.object_key,
                file_type=version.file_type,
                parse_options=dict(version.parse_options),
            )

    async def _save(
        self,
        context: JobContext,
        parsed: ParsedUnits,
        mentions: Sequence[LlmMention] = (),
    ) -> None:
        async with context.sessions() as session, session.begin():
            job = await context.lock_job(session)
            version = await DocumentVersionRepository(session).get(
                context.job.version_id, for_update=True
            )
            if version is None:
                raise version_not_found()
            await DocumentChunkRepository(session).replace_for_version(
                version, parsed.chunks
            )
            # 旧切片已被替换：自动生成的关系作废，复核过的关系保留结论、等待重建时刷新证据
            await GraphRepository(session).reset_for_reparse(version.id)
            version.status = "parsed"
            version.parse_status = parsed.status
            version.page_count = parsed.page_count
            version.parse_stats = parsed.stats
            version.parse_warnings = parsed.warnings
            version.parser_version = parsed.parser_version
            version.pdf_object_key = parsed.pdf_object_key
            # 从解析出的条文首尾自动回填缺失的文号、日期与制定机关（不覆写人工已填值，也不自动改动时效状态）
            extracted = extract_document_metadata(parsed.chunks)
            if version.document_number is None and extracted.document_number is not None:
                version.document_number = extracted.document_number
            if version.published_date is None and extracted.published_date is not None:
                version.published_date = extracted.published_date
            if version.effective_date is None and extracted.effective_date is not None:
                version.effective_date = extracted.effective_date
            if extracted.issuer is not None:
                document = await DocumentRepository(session).get(
                    version.document_id, for_update=True
                )
                if document is not None and (
                    document.issuer is None
                    or (document.external_id or "").startswith("crawl:")
                ):
                    document.issuer = extracted.issuer
            if self.auto_approve and parsed.status == "completed":
                version.status = "indexing"
                await ImportJobRepository(session).add(
                    ImportJob(
                        version_id=version.id,
                        kind="index",
                        run_after=context.now(),
                        created_by=context.job.created_by,
                    )
                )
            if self.build_graph:
                await build_version_relations_quietly(session, version.id, llm=mentions)
            context.succeed(job)
