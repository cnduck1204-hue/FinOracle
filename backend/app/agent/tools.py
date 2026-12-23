import re
import unicodedata
from uuid import UUID

from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.articles import ArticleArguments, get_article
from app.agent.calculator import (
    CalculateArguments,
    calculate_regulatory_ratio_with_basis,
)
from app.agent.citations import EvidenceId, reference_from_chunk, reference_from_version
from app.agent.context import MAX_CHARS_PER_EXCERPT, ChatContext
from app.agent.outline import OutlineArguments, get_document_outline
from app.agent.regulations import StatusArguments, get_document_status
from app.agent.relations import RelatedArguments, get_related_documents
from app.agent.version_diff import CompareVersionsArguments, compare_versions_tool
from app.rag import DEFAULT_INGEST
from app.rag.pipelines import PipelineRegistry
from app.rag.pipelines.registry import GRAPH_HYBRID_PIPELINE, STRUCTURED_PIPELINE
from app.repositories.documents import (
    DocumentChunkRepository,
    DocumentVersionRepository,
)
from app.schemas.chat import ChatChunkCitation, ChatRequest, ChatTurn
from app.schemas.search import QueryText, SearchRequest
from app.services.search import search

MAX_TOOL_EXECUTIONS = 8
SEARCH_TOOL = "search_knowledge"
ARTICLE_TOOL = "get_article"
STATUS_TOOL = "get_document_status"
RELATED_TOOL = "get_related_documents"
COMPARE_VERSIONS_TOOL = "compare_document_versions"
CALC_TOOL = "calculate_regulatory_ratio"
OUTLINE_TOOL = "get_document_outline"
REUSE_TOOL = "reuse_answer_evidence"


class SearchArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: QueryText
    include_not_yet_effective: bool = False
    include_repealed: bool = False


class ReuseEvidenceArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    turn_id: UUID


ToolArguments = (
    SearchArguments
    | ArticleArguments
    | StatusArguments
    | RelatedArguments
    | CompareVersionsArguments
    | CalculateArguments
    | OutlineArguments
    | ReuseEvidenceArguments
)


_TOOL_SCHEMAS = {
    SEARCH_TOOL: (
        SearchArguments,
        "按主题、术语或场景检索条文及证据。默认排除废止和未生效制度。"
        "查历史或旧版才开 include_repealed，查未生效新规才开 include_not_yet_effective。",
    ),
    ARTICLE_TOOL: (
        ArticleArguments,
        "按制度和条号精确查原文。多处命中时按返回的候选位置消歧。",
    ),
    STATUS_TOOL: (
        StatusArguments,
        "核对制度版本、效力及生效日期，含已知废止的前身。",
    ),
    RELATED_TOOL: (
        RelatedArguments,
        "查制度间的废止、修订、依据和引用关系。没有记录不代表没有关系。",
    ),
    COMPARE_VERSIONS_TOOL: (
        CompareVersionsArguments,
        "对比同一制度的新旧版本或其废止的前身，返回增删、修订条文摘要。",
    ),
    CALC_TOOL: (
        CalculateArguments,
        "测算监管指标、分类下限或期限，附可查到的依据。金额须同单位，只传已知条件。",
    ),
    OUTLINE_TOOL: (
        OutlineArguments,
        "总结制度、生成合规清单时获取章节目录和代表性条文。",
    ),
    REUSE_TOOL: (
        ReuseEvidenceArguments,
        "按历史 turn_id 复核原答复引用。新主张仍须另查。",
    ),
}


def _parameters(schema: type[BaseModel]) -> dict:
    parameters = schema.model_json_schema()
    # Pydantic 自动生成的英文标题与工具名、参数名重复。
    for node in (parameters, *parameters["properties"].values()):
        node.pop("title", None)
        # Null defaults are annotations, not validation. Keep every nullable
        # type, bound, and meaningful default (including false and zero).
        if node.get("default") is None:
            node.pop("default", None)
    return parameters


TOOL_DEFINITIONS = [
    {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": _parameters(schema),
        },
    }
    for name, (schema, description) in _TOOL_SCHEMAS.items()
]

_TOOL_ERRORS = {
    "INVALID_TOOL_ARGUMENTS": "查询条件不完整",
    "ALREADY_SEARCHED": "已查询过相同条件",
    "TOOL_BUDGET_EXHAUSTED": "本轮查询次数已用完",
    "ARTICLE_LOOKUP_RESERVED": "已为旧版原文保留一次查询",
    "DOCUMENT_NOT_FOUND": "未找到已发布的制度",
    "DOCUMENT_AMBIGUOUS": "匹配到多部制度或版本",
    "ARTICLE_NOT_FOUND": "未找到指定条文",
    "ARTICLE_AMBIGUOUS": "匹配到多个条文位置",
    "VERSION_NOT_FOUND": "未找到指定版本",
    "VERSION_DIFF_UNAVAILABLE": "该制度暂无可对比的历史版本",
    "HISTORY_EVIDENCE_UNAVAILABLE": "原答复的出处当前不可复核",
}


def parse_tool_arguments(name: str, raw: object) -> ToolArguments | None:
    schema, _ = _TOOL_SCHEMAS[name]
    try:
        return schema.model_validate(raw)
    except ValidationError:
        return None


def tool_target(args: ToolArguments | None) -> str | None:
    if isinstance(args, SearchArguments):
        return args.query
    if isinstance(args, ArticleArguments):
        return f"{args.document} · {args.article}"
    if isinstance(args, StatusArguments):
        return " · ".join(part for part in (args.document, args.version_hint) if part)
    if isinstance(args, RelatedArguments):
        return args.document
    if isinstance(args, CompareVersionsArguments):
        return f"{args.document} · {args.article}" if args.article else args.document
    if isinstance(args, CalculateArguments):
        return {
            "capital_adequacy": "资本充足率测算",
            "solvency": "偿付能力测算",
            "overdue_classification": "逾期风险分类判定",
            "deadline": "法定期限推算",
            "insurance_alm": "保险资产负债管理指标测算",
            "statutory_reserve": "法定公积金测算",
        }[args.kind]
    if isinstance(args, OutlineArguments):
        return f"{args.document} · {args.focus}" if args.focus else args.document
    return None


def tool_summary(name: str, result: dict) -> str:
    if error := result.get("error"):
        return _TOOL_ERRORS.get(error, "查询失败")
    if name == RELATED_TOOL:
        count = len(result.get("relations", []))
        return f"返回 {count} 条关系" if count else "没有记录到相关关系"
    if name == COMPARE_VERSIONS_TOOL:
        total = result.get("total_changes", 0)
        return f"发现 {total} 条变动" if total else "查询范围内未发现条文变动"
    if name == CALC_TOOL:
        return result.get("summary") or "已完成指标测算"
    if name == OUTLINE_TOOL:
        chapters = len(result.get("chapters", []))
        items = len(result.get("evidence", []))
        return (
            f"返回 {chapters} 章目录与 {items} 条核心依据"
            if items
            else "未取得制度目录"
        )
    matches = result.get("evidence_ids", result.get("evidence", []))
    if not matches:
        return "未取得可引用的依据"
    unit = {
        SEARCH_TOOL: "条依据",
        ARTICLE_TOOL: "段条文",
        STATUS_TOOL: "个制度版本",
        REUSE_TOOL: "条原有依据",
    }[name]
    summary = f"返回 {len(matches)} {unit}"
    if name == REUSE_TOOL and (unavailable := result.get("unavailable")):
        summary += f"，{unavailable} 条不可复核"
    return summary


class ChatTools:
    def __init__(
        self,
        request: ChatRequest,
        session: AsyncSession,
        pipelines: PipelineRegistry,
        approved_turns: dict[UUID, ChatTurn],
        *,
        search_pipeline: str = GRAPH_HYBRID_PIPELINE,
        max_tool_executions: int = MAX_TOOL_EXECUTIONS,
    ) -> None:
        self.request = request
        self.session = session
        self.pipelines = pipelines
        self.approved_turns = approved_turns
        self.search_pipeline = search_pipeline
        self.max_tool_executions = max_tool_executions
        self.executed: set[tuple[str, str]] = set()
        self._reused: set[tuple[str, str]] = set()
        self.last_budget: dict = {}
        self._comparison = bool(
            re.search(
                r"新旧|旧版|旧规|前身|修订前|对比|比较|区别|差异|变化|变动",
                request.question,
            )
        )
        self._historical: set[str] = set()
        self._checked_old = False

    @property
    def remaining_calls(self) -> int:
        return self.max_tool_executions - len(self.executed)

    async def execute(
        self, name: str, args: ToolArguments | None, context: ChatContext
    ) -> dict:
        self.last_budget = dict(
            remaining_before=self.remaining_calls,
            chars_before=context.remaining_chars,
            decision="reject",
            reason=None,
        )
        try:
            result = await self._execute(name, args, context)
            if self._comparison:
                for item in result.get("evidence", []):
                    if item.get("validity_status") != "repealed" or not item.get(
                        "document"
                    ):
                        continue
                    self._historical.add(item["document"])
                    if isinstance(args, ArticleArguments) and not result.get(
                        "truncated"
                    ):
                        self._checked_old = True
            if not self.last_budget["reason"]:
                self.last_budget["reason"] = result.get("error", "requested")
            return result
        finally:
            self.last_budget.update(
                remaining_after=self.remaining_calls,
                chars_after=context.remaining_chars,
            )

    def _historical_query(
        self, args: SearchArguments
    ) -> ArticleArguments | SearchArguments:
        query = unicodedata.normalize("NFKC", args.query)
        matches = [
            doc
            for doc in self._historical
            if unicodedata.normalize("NFKC", doc) in query
        ]
        if len(matches) != 1:
            return args
        labels = re.findall(
            r"第[零〇一二两三四五六七八九十百千0-9]{1,12}条(?:之[零〇一二两三四五六七八九十百千0-9]{1,12})?",
            query,
        )
        if len(labels) == 1:
            article = parse_tool_arguments(
                ARTICLE_TOOL,
                dict(document=matches[0], article=labels[0], include_related=True),
            )
            if isinstance(article, ArticleArguments):
                self.last_budget.update(
                    reason="historical_article",
                    effective_tool=ARTICLE_TOOL,
                    effective_args={
                        "article": article.article,
                        "include_related": True,
                    },
                )
                return article
        if not args.include_repealed:
            self.last_budget.update(
                reason="historical_search",
                effective_tool=SEARCH_TOOL,
                effective_args={"include_repealed": True},
            )
            return args.model_copy(update={"include_repealed": True})
        return args

    async def _execute(
        self, name: str, args: ToolArguments | None, context: ChatContext
    ) -> dict:
        if args is None:
            return {"error": "INVALID_TOOL_ARGUMENTS"}
        if isinstance(args, SearchArguments) and self._historical:
            args = self._historical_query(args)
            if isinstance(args, ArticleArguments):
                name = ARTICLE_TOOL
        key = name, args.model_dump_json()
        if isinstance(args, ArticleArguments) and args.start_ordinal is None:
            hit = context.article_hits.get((args.document, args.article))
            if hit is not None and self._comparison:
                self.last_budget.update(decision="reuse", reason="complete_article")
                return {
                    "evidence": [],
                    "evidence_ids": [hit],
                    "truncated": False,
                    "note": "该条原文已完整返回，沿用此前依据，未扩查相邻条文。",
                }
            # A same-turn exact lookup or calculation may already have shown
            # this unique, single-part article. A new expansion or explicit
            # location is a different request and must run normally.
            if (
                hit is not None
                and not args.include_related
                and hit in context.evidence_ids
                and hit not in context.truncated_ids
                and key not in self.executed
                and key not in self._reused
            ):
                self._reused.add(key)
                self.last_budget.update(decision="reuse", reason="complete_article")
                return {"evidence": [], "evidence_ids": [hit], "truncated": False}
        if key in self.executed or key in self._reused:
            return {"error": "ALREADY_SEARCHED", "message": "请参考此前的查询结果。"}
        if self.remaining_calls <= 0:
            return {"error": "TOOL_BUDGET_EXHAUSTED"}

        reserve = (
            self._historical
            and not self._checked_old
            and (
                isinstance(args, (OutlineArguments, StatusArguments, RelatedArguments))
                or isinstance(args, SearchArguments)
                and not args.include_repealed
            )
        )
        if reserve and self.remaining_calls == 1:
            self.last_budget.update(reason="reserve_historical_article")
            return {
                "error": "ARTICLE_LOOKUP_RESERVED",
                "message": "请用 get_article 查旧版关键条文并带 include_related=true，或含废止制度检索。",
            }
        self.executed.add(key)
        self.last_budget["decision"] = "execute"
        # Keep one excerpt available for the missing side. Restore unspent
        # characters even if a query fails; never increase the turn total.
        held = min(context.remaining_chars, MAX_CHARS_PER_EXCERPT) if reserve else 0
        context.remaining_chars -= held
        try:
            return await self._dispatch(args, context)
        finally:
            context.remaining_chars += held

    async def _dispatch(self, args: ToolArguments, context: ChatContext) -> dict:
        if isinstance(args, ArticleArguments):
            result = await get_article(
                args, self.request.document_ids, self.session, context
            )
            if (
                args.document in self._historical
                and result.get("evidence_ids")
                and not result.get("truncated")
            ):
                self._checked_old = True
            return result
        if isinstance(args, StatusArguments):
            return await get_document_status(
                args, self.request.document_ids, self.session, context
            )
        if isinstance(args, RelatedArguments):
            return await get_related_documents(
                args, self.request.document_ids, self.session, context
            )
        if isinstance(args, CompareVersionsArguments):
            return await compare_versions_tool(
                args,
                self.request.document_ids,
                self.session,
                context,
                question=self.request.question,
            )
        if isinstance(args, CalculateArguments):
            return await calculate_regulatory_ratio_with_basis(
                args, self.request.document_ids, self.session, context
            )
        if isinstance(args, OutlineArguments):
            return await get_document_outline(
                args, self.request.document_ids, self.session, context
            )
        if isinstance(args, ReuseEvidenceArguments):
            return await self._reuse_evidence(args.turn_id, context)
        available_names = {p.name for p in self.pipelines.all()}
        chosen_pipeline = (
            self.search_pipeline
            if self.search_pipeline in available_names
            else STRUCTURED_PIPELINE
        )
        response = await search(
            SearchRequest(
                query=args.query,
                document_ids=self.request.document_ids,
                pipeline=chosen_pipeline,
                include_repealed=args.include_repealed,
                include_not_yet_effective=args.include_not_yet_effective,
                top_k=7,
            ),
            self.session,
            self.pipelines,
            as_of=context.as_of,
        )
        added = context.add_evidence(response.results)
        available = [
            row.chunk_id
            for row in response.results
            if row.chunk_id in context.evidence_ids
        ]
        result: dict = {"evidence": added}
        if len(available) > len(added):
            result["evidence_ids"] = available
        if len(available) < len(response.results) and not context.remaining_chars:
            result["note"] = "本轮摘录预算已用完，部分命中未返回。"
        return result

    async def _reuse_evidence(self, turn_id: UUID, context: ChatContext) -> dict:
        turn = self.approved_turns.get(turn_id)
        if turn is None or turn.result is None or not turn.result.citations:
            return {"error": "HISTORY_EVIDENCE_UNAVAILABLE"}
        allowed = set(self.request.document_ids or ())
        chunks = {}
        versions = {}
        for citation in turn.result.citations:
            if allowed and citation.document.id not in allowed:
                continue
            if isinstance(citation, ChatChunkCitation):
                chunks[citation.chunk_id] = (citation.document.id, citation.version.id)
            else:
                versions[citation.version.id] = citation.document.id
        async with self.session.begin():
            rows = await DocumentChunkRepository(self.session).published_with_context(
                list(chunks)
            )
            records = await DocumentVersionRepository(
                self.session
            ).published_with_document(list(versions))
        refs = [
            reference_from_chunk(chunk, version, document)
            for chunk, version, document in rows
            if chunk.ingest == DEFAULT_INGEST
            and chunks[chunk.id] == (document.id, version.id)
        ]
        evidence = context.add_evidence(refs)
        available: list[EvidenceId] = [
            ref.chunk_id for ref in refs if ref.chunk_id in context.evidence_ids
        ]
        for version, document in records:
            if versions[version.id] == document.id:
                item = context.add_version_evidence(
                    reference_from_version(version, document),
                    requested_version_found=True,
                )
                evidence.append(item)
                available.append(item["id"])
        if not available:
            return {"error": "HISTORY_EVIDENCE_UNAVAILABLE"}
        return {
            "evidence": evidence,
            "evidence_ids": available,
            "unavailable": len(turn.result.citations) - len(available),
        }
