"""用大模型复核规则识别出的关系：纠正类型、在候选里选出被引用的制度。

只处理自动生成、未经复核的规则关系，复核过的和手工的不碰。模型的回答只在“确信程度高”时采纳，
采纳后关系的方法记为 ``llm``，管理员仍可确认或驳回。成本受 ``limit`` 限制：每类任务至多
调用这么多次。

规则重建会替换自动生成的规则与模型关系，所以重建之后需要重新运行本步骤。
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.graph import canonical_key
from app.graph.extract import quotes_other_regulations
from app.graph.llm import RelationJudge
from app.graph.resolve import similar_keys
from app.repositories.graph import GraphRepository

logger = logging.getLogger(__name__)

# 摘录里有这些字眼、却被规则判为“引用”的关系，值得让模型再看一眼
CUES = (
    "废止",
    "失效",
    "停止执行",
    "不再执行",
    "修订",
    "修改",
    "取代",
    "替代",
    "调整",
    "废除",
)
# 采纳模型结论的关系置信度；目标消歧最高不超过它
LLM_CONFIDENCE = 80
RELINK_CONFIDENCE = 75
# 模型认为“并不是对该制度的关系”时，压低置信度让它进入待关注列表
DOUBTFUL_CONFIDENCE = 40
MAX_CANDIDATES = 5


@dataclass(slots=True)
class LlmRefineResult:
    # 实际发给模型的问题数
    asked: int = 0
    # 模型没有给出可用回答（接口出错、格式不对、取值超出范围）
    no_answer: int = 0
    # 类型被改正的、模型同意规则判断的、模型认为存疑的
    reclassified: int = 0
    agreed: int = 0
    doubtful: int = 0
    # 目标被连到库内制度的
    relinked: int = 0


async def refine_relations(
    sessions: async_sessionmaker[AsyncSession],
    judge: RelationJudge,
    *,
    limit: int = 50,
    on_progress: Callable[[str, int, int], None] | None = None,
) -> LlmRefineResult:
    result = LlmRefineResult()
    await _classify(sessions, judge, limit, result, on_progress)
    await _relink(sessions, judge, limit, result, on_progress)
    return result


async def _classify(sessions, judge, limit, result, on_progress) -> None:
    async with sessions() as session, session.begin():
        graph = GraphRepository(session)
        items = [
            (
                relation.id,
                relation.relation_type,
                source_title,
                relation.target_title,
                await graph.mention_excerpts(relation.id) or [relation.excerpt],
            )
            for relation, source_title in await graph.cue_candidates(CUES, limit * 2)
            # “关于修改部分规章的决定”附有被修改规章的全文，摘录里的“同时废止”不是决定本身的
            # 废止；规则已有意把它们降为引用，模型只看摘录会改回去（真实库试跑里出现过）
            if not quotes_other_regulations(source_title)
        ][:limit]

    for number, (relation_id, current, source, target, excerpts) in enumerate(
        items, start=1
    ):
        if on_progress:
            on_progress("classify", number, len(items))
        # 带字眼的摘录排在前面，模型最先看到
        excerpts.sort(key=lambda text: not any(cue in text for cue in CUES))
        result.asked += 1
        verdict = await judge.classify(
            source_title=source, target_title=target, excerpts=excerpts
        )
        if verdict is None:
            result.no_answer += 1
            continue
        if verdict.certainty != "high":
            continue
        if verdict.relation_type == current:
            result.agreed += 1
        elif verdict.relation_type == "none":
            if await _update(
                sessions,
                relation_id,
                expect_type=current,
                confidence=DOUBTFUL_CONFIDENCE,
            ):
                result.doubtful += 1
        elif await _update(
            sessions,
            relation_id,
            expect_type=current,
            relation_type=verdict.relation_type,
            confidence=LLM_CONFIDENCE,
        ):
            result.reclassified += 1


async def _relink(sessions, judge, limit, result, on_progress) -> None:
    async with sessions() as session, session.begin():
        graph = GraphRepository(session)
        entries = await graph.title_index_entries()
        titles = {document_id: title for document_id, title, _ in entries}
        numbers = {document_id: nums for document_id, _, nums in entries}
        by_key: dict[str, list[UUID]] = {}
        for document_id, title, _ in entries:
            by_key.setdefault(canonical_key(title), []).append(document_id)
        pending = [
            (
                relation.id,
                relation.source_document_id,
                source_title,
                relation.target_title,
                relation.target_key,
                relation.target_number,
                relation.excerpt,
            )
            # 多取一些：很多未收录的引用在库里根本没有相近的制度，不必问模型
            for relation, source_title in await graph.unresolved_candidates(limit * 20)
        ]

    asked = 0
    for number, (rid, source_id, source, cited, key, number_, excerpt) in enumerate(
        pending, start=1
    ):
        if asked >= limit:
            break
        near = [
            document_id
            for near_key in similar_keys(key, by_key, limit=MAX_CANDIDATES)
            for document_id in by_key[near_key]
            if document_id != source_id
        ][:MAX_CANDIDATES]
        if not near:
            continue
        if on_progress:
            on_progress("relink", number, len(pending))
        asked += 1
        result.asked += 1
        verdict = await judge.choose_target(
            source_title=source,
            cited_title=cited,
            cited_number=number_,
            excerpt=excerpt,
            candidates=[
                {
                    "标题": titles[document_id],
                    "文号": (numbers.get(document_id) or [None])[0],
                }
                for document_id in near
            ],
        )
        if verdict is None:
            result.no_answer += 1
        elif (
            verdict.certainty == "high"
            and verdict.choice is not None
            and await _update(
                sessions,
                rid,
                expect_unresolved=True,
                target_document_id=near[verdict.choice],
                confidence_at_most=RELINK_CONFIDENCE,
            )
        ):
            result.relinked += 1


async def _update(
    sessions: async_sessionmaker[AsyncSession],
    relation_id: int,
    *,
    expect_type: str | None = None,
    expect_unresolved: bool = False,
    relation_type: str | None = None,
    target_document_id: UUID | None = None,
    confidence: int | None = None,
    confidence_at_most: int | None = None,
) -> bool:
    """在自己的事务里改一条关系；期间它被复核、被重建或被别人改过就放弃。"""
    async with sessions() as session, session.begin():
        row = await GraphRepository(session).get(relation_id, for_update=True)
        if row is None or row.method != "rule" or row.review_status != "auto":
            return False
        if expect_type is not None and row.relation_type != expect_type:
            return False
        if expect_unresolved and row.target_document_id is not None:
            return False
        if relation_type is not None:
            row.relation_type = relation_type
        if target_document_id is not None:
            row.target_document_id = target_document_id
        if confidence is not None:
            row.confidence = confidence
        if confidence_at_most is not None:
            row.confidence = min(row.confidence, confidence_at_most)
        if relation_type is not None or target_document_id is not None:
            row.method = "llm"
        return True
