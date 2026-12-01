"""解析任务：调用默认方案的解析器，保存切片并更新版本。

成功后版本进入 parsed（待校验），失败时为 failed。结果写入前锁定任务确认归属，切片替换、
版本更新与任务完成在同一事务中提交。
"""

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.import_job import ImportJob
from app.rag.models import ParsedUnits, SourceFile
from app.rag.pipelines.base import UnitParser
from app.repositories.documents import (
    DocumentChunkRepository,
    DocumentVersionRepository,
)
from app.repositories.graph import GraphRepository
from app.repositories.import_jobs import ImportJobRepository
from app.services.document_errors import version_not_found
from app.services.graph_build import build_version_relations_quietly
from app.worker.runtime import JobContext


class ParseHandler:
    kind = "parse"

    def __init__(
        self,
        parser: UnitParser,
        *,
        auto_approve: bool = False,
        build_graph: bool = True,
    ) -> None:
        self.parser = parser
        # 为 True 时，完整解析（没有待 OCR 图片）的版本直接进入向量化，无需人工批准
        self.auto_approve = auto_approve
        # 解析完成后抽取制度关系；失败只记录日志，不影响解析结果
        self.build_graph = build_graph

    async def run(self, context: JobContext) -> None:
        source = await self._start(context)
        parsed = await self.parser.parse(context, source)
        await self._save(context, parsed)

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

    async def _save(self, context: JobContext, parsed: ParsedUnits) -> None:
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
                await build_version_relations_quietly(session, version.id)
            context.succeed(job)
