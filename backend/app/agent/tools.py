from uuid import UUID

from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.articles import ArticleArguments, get_article
from app.agent.calculator import (
    CalculateArguments,
    calculate_regulatory_ratio_with_basis,
)
from app.agent.citations import EvidenceId, reference_from_chunk, reference_from_version
from app.agent.context import ChatContext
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

MAX_TOOL_EXECUTIONS = 6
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
        "在用户可见的金融制度资料中检索条文，返回正文及引用 ID。"
        "默认按当前现行口径排除已废止制度以及尚未生效或生效日晚于当日的新规；"
        "仅当用户明确询问历史年份、旧版或已废止制度时，将 include_repealed 设为 true；"
        "仅当用户明确询问最新已发布但尚未生效的未来新规时，将 include_not_yet_effective 设为 true。",
    ),
    ARTICLE_TOOL: (
        ArticleArguments,
        "按制度和条号精确读取发布版本的条文。多个候选时返回定位选项。"
        "用户询问某条文的相关条文、关联条文或上下文规定时，将 include_related 设为 true 以同时召回同节相邻条文与本制度内引用该条文的条文。",
    ),
    STATUS_TOOL: (
        StatusArguments,
        "查询已发布的制度版本、登记时效、生效和核验日期。指定版本时传入版本线索。",
    ),
    RELATED_TOOL: (
        RelatedArguments,
        "查询一部已发布制度与其他制度的关系：它废止、修订、依据、引用了谁，"
        "以及谁废止、修订、依据、引用了它。每条关系附原文依据。"
        "只含条文写明的关系，没有记录不代表没有。",
    ),
    COMPARE_VERSIONS_TOOL: (
        CompareVersionsArguments,
        "对比同一制度的新旧版本，或对比现行制度与其废止的前身制度（如新版《商业银行资本管理办法》与旧版试行办法）的条文差异，返回新增、删除与修订条文摘要。",
    ),
    CALC_TOOL: (
        CalculateArguments,
        "确定性计算与规则判定工具：支持商业银行资本充足率、保险公司偿付能力、贷款逾期天数与多条件风险分类下限（严格区分超过/达到及7天技术性逾期例外）、以及法定期限截止日推算（年报/半年报截止日、反洗钱10年保存期），并自动附带法定依据条文与前端交互组件参数。",
    ),
    OUTLINE_TOOL: (
        OutlineArguments,
        "获取一部已发布制度的完整章节目录与代表性关键条文摘要。用于总结整份制度或生成合规自查清单。",
    ),
    REUSE_TOOL: (
        ReuseEvidenceArguments,
        "总结或改写已交付答复时，按上下文中的轮次 ID 复核原引用。新的制度主张请另行查证。",
    ),
}

TOOL_DEFINITIONS = [
    {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": schema.model_json_schema(),
        },
    }
    for name, (schema, description) in _TOOL_SCHEMAS.items()
]

_TOOL_ERRORS = {
    "INVALID_TOOL_ARGUMENTS": "查询条件不完整",
    "ALREADY_SEARCHED": "已查询过相同条件",
    "TOOL_BUDGET_EXHAUSTED": "本轮查询次数已用完",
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
        return f"发现 {total} 条变动" if total else "两个版本条文无实质差异"
    if name == CALC_TOOL:
        return result.get("summary") or "已完成指标测算"
    if name == OUTLINE_TOOL:
        chapters = len(result.get("chapters", []))
        items = len(result.get("evidence", []))
        return f"返回 {chapters} 章目录与 {items} 条核心依据" if items else "未取得制度目录"
    matches = result.get("evidence_ids", result.get("evidence", []))
    if not matches:
        return "未取得可引用的依据"
    unit = {
        SEARCH_TOOL: "条依据",
        ARTICLE_TOOL: "段条文",
        STATUS_TOOL: "个制度版本",
        RELATED_TOOL: "条关系",
        REUSE_TOOL: "条原有依据",
    }[name]
    return f"返回 {len(matches)} {unit}"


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
        self.empty_search_streak = 0

    @property
    def remaining_calls(self) -> int:
        return self.max_tool_executions - len(self.executed)

    async def execute(
        self, name: str, args: ToolArguments | None, context: ChatContext
    ) -> dict:
        if args is None:
            return {"error": "INVALID_TOOL_ARGUMENTS"}
        key = name, args.model_dump_json()
        if key in self.executed:
            return {"error": "ALREADY_SEARCHED", "message": "请参考此前的查询结果。"}
        if not self.remaining_calls:
            return {"error": "TOOL_BUDGET_EXHAUSTED"}

        self.executed.add(key)
        if isinstance(args, ArticleArguments):
            return await get_article(
                args, self.request.document_ids, self.session, context
            )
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
                args, self.request.document_ids, self.session, context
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
        if self.empty_search_streak >= 2:
            return {
                "evidence": [],
                "note": "连续检索未新增有效依据，请停止重复检索并直接基于已有依据或说明库内缺口作答。",
            }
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
        if added:
            self.empty_search_streak = 0
        else:
            self.empty_search_streak += 1
        return {"evidence": added}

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
