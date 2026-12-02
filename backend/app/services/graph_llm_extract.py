"""让模型通读一个版本的条文，列出其中引用的制度；结果交给 build_version_relations 与规则合并。

读条文要走网络、耗时可能几十秒，所以绝不放在数据库事务里：先读出文本，释放连接，读完再开事务写入。
模型不可用、超时或回答不合格都只是少读到一些，规则识别的结果不受影响。
"""

import asyncio
import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import GraphLlmSettings
from app.graph import canonical_key, extract_number
from app.graph.extract import is_repeal_notice
from app.graph.llm import RelationJudge
from app.graph.llm_extract import LlmMention, batches, verify
from app.models.document import Document, DocumentVersion
from app.repositories.documents import DocumentChunkRepository
from app.repositories.graph import GraphRepository

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class ReadResult:
    mentions: list[LlmMention] = field(default_factory=list)
    # 发给模型的请求数，以及其中没有得到可用回答（出错、超时）的
    asked: int = 0
    failed: int = 0


def create_judge(settings: GraphLlmSettings | None = None) -> RelationJudge | None:
    """配置了密钥且未关闭时返回调用模型的对象，否则 None（只用规则识别）。"""
    settings = settings or GraphLlmSettings()
    if not settings.usable:
        return None
    return RelationJudge(settings)


async def read_chunks(
    judge: RelationJudge,
    *,
    source_title: str,
    texts: Sequence[str],
    own_numbers: Sequence[str] = (),
    concurrency: int = 6,
    seconds: float = 180,
    semaphore: asyncio.Semaphore | None = None,
) -> ReadResult:
    """逐段阅读切片，返回核对过原文的引用。mention.chunk_index 是 texts 中的位置。

    ``seconds`` 是单次请求的时间上限（不含排队等待并发名额的时间）；超时的请求算没有得到回答，
    其余照常采用。批量重建时传入共用的 ``semaphore``，让多个版本合起来也不超过并发上限。
    """
    result = ReadResult()
    if is_repeal_notice(source_title):
        # 批量废止通知的正文是被废止文件的清单，规则逐件识别得很准，不必再读
        return result
    groups = batches(texts)
    if not groups:
        return result
    own_keys = frozenset({canonical_key(source_title)})
    numbers = frozenset(own_numbers)
    semaphore = semaphore or asyncio.Semaphore(concurrency)

    async def ask(group: list[int]):
        async with semaphore:
            try:
                return await asyncio.wait_for(
                    judge.extract_references(
                        source_title=source_title, segments=[texts[i] for i in group]
                    ),
                    timeout=seconds,
                )
            except TimeoutError:
                logger.warning("graph_llm_extract_timeout")
                return None

    tasks = {asyncio.ensure_future(ask(group)): group for group in groups}
    await asyncio.wait(tasks)

    result.asked = len(groups)
    seen: set[tuple[int, str, str]] = set()
    for task in sorted(tasks, key=lambda item: tasks[item][0]):
        group = tasks[task]
        try:
            references = task.result()
        except Exception:
            logger.warning("graph_llm_extract_failed", exc_info=True)
            references = None
        if references is None:
            result.failed += 1
            continue
        for reference in references:
            if not 0 <= reference.chunk < len(group):
                continue
            index = group[reference.chunk]
            mention = verify(
                index, reference, texts[index], own_keys=own_keys, own_numbers=numbers
            )
            if mention is None:
                continue
            identity = (index, canonical_key(mention.title), mention.relation_type)
            if identity not in seen:
                seen.add(identity)
                result.mentions.append(mention)
    return result


async def document_identity(
    sessions: async_sessionmaker[AsyncSession], document_id: UUID
) -> tuple[str, list[str]]:
    """制度的登记标题与各版本规范化后的文号。"""
    async with sessions() as session, session.begin():
        document = await session.get(Document, document_id)
        title = document.title if document is not None else ""
        numbers = [
            number
            for raw in await GraphRepository(session).version_numbers(document_id)
            if (number := extract_number(raw))
        ]
    return title, numbers


async def read_version(
    sessions: async_sessionmaker[AsyncSession],
    judge: RelationJudge,
    version_id: UUID,
    settings: GraphLlmSettings,
    *,
    semaphore: asyncio.Semaphore | None = None,
) -> ReadResult:
    """读出版本已保存的条文并让模型通读（重建脚本用）。"""
    async with sessions() as session, session.begin():
        version = await session.get(DocumentVersion, version_id)
        if version is None:
            return ReadResult()
        document_id = version.document_id
        texts = [
            chunk.content
            for chunk in await DocumentChunkRepository(session).all_for_version(
                version_id
            )
        ]
    title, numbers = await document_identity(sessions, document_id)
    return await read_chunks(
        judge,
        source_title=title,
        texts=texts,
        own_numbers=numbers,
        concurrency=settings.graph_llm_concurrency,
        seconds=settings.graph_llm_extract_seconds,
        semaphore=semaphore,
    )
