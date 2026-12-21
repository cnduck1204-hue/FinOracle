"""Closed, single-intent requests only. No model draft enters this path."""

import re
from collections.abc import AsyncIterator
from time import perf_counter

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.articles import ArticleArguments, article_label, get_basis_articles
from app.agent.citations import (
    CitationBuilder,
    EvidenceId,
    insufficient,
    review_evidence,
)
from app.agent.context import ChatContext
from app.agent.delivery import TurnEvidence
from app.agent.regulations import StatusArguments, get_document_status
from app.agent.regulatory_decisions import RegulatoryCase, parse_case
from app.agent.regulatory_evidence import verified_basis
from app.schemas.chat import (
    AnswerCheck,
    ChatParagraph,
    ChatReference,
    ChatRequest,
    ChatResponse,
    ChatToolStep,
    ChatVersionReference,
    VerifiedSummary,
)

_TITLE = r"(?:请)?(?:查询|查阅|列出|显示|给出|提供|问|查)?《([\u3400-\u9fffA-Za-z0-9（）()·、]{2,150})》"
_ARTICLE = re.compile(
    _TITLE
    + r"(第[一二三四五六七八九十百千万零〇0-9]{1,8}条(?:之[一二三四五六七八九十0-9]{1,3})?)(?:的)?(?:原文|全文|内容|规定了什么|是怎么规定的|怎么规定的|具体内容是什么|原文是什么)?[。？?]?"
)
_STATUS = re.compile(
    _TITLE
    + r"(?:[（(]?(\d{4}年?版)[）)]?)?(?:的)?(?:目前|现在|当前)?(?:时效|有效性|时效状态|是否仍然有效|是否仍有效|是否有效|还有效吗|是否现行有效|是否已废止)[。？?]?"
)


def exact_request(question: str) -> ArticleArguments | StatusArguments | None:
    if match := _ARTICLE.fullmatch(question):
        if label := article_label(match[2]):
            return ArticleArguments(document=match[1], article=label)
    if match := _STATUS.fullmatch(question):
        return StatusArguments(document=match[1], version_hint=match[2])
    return None


def _current(source: ChatReference, context: ChatContext) -> bool:
    v = source.version
    return (
        v.validity_status == "effective"
        and (not v.effective_date or v.effective_date <= context.as_of)
        and (not v.expiry_date or v.expiry_date > context.as_of)
    )


def _quoted_floors(
    source: ChatReference, evidence: TurnEvidence, context: ChatContext
) -> list[tuple[str, str]]:
    """Project a whole reviewed list, never individual numbers from mixed prose."""
    lines = source.content.strip().splitlines()
    if not 3 <= len(lines) <= 5 or not lines[0].endswith("最低要求："):
        return []
    basis = verified_basis(
        source.document.title, (source.article,), evidence.sources, context.as_of
    )
    if (
        not basis
        or basis.version_id != str(source.version.id)
        or basis.document_id != str(source.document.id)
        or evidence.by_alias.get(basis.references[source.article]) != source.chunk_id
    ):
        return []
    metrics = []
    for index, line in zip("一二三四", lines[1:], strict=False):
        match = re.fullmatch(
            rf"（{index}）([\u4e00-\u9fff]{{2,24}})不得低于([0-9]+(?:\.[0-9]+)?%)。",
            line,
        )
        if not match:
            return []
        metrics.append((match[1], "≥" + match[2]))
    return metrics if len(dict(metrics)) == len(metrics) else []


async def verified_lookup(
    request: ChatRequest,
    session: AsyncSession,
    context: ChatContext,
    trace: dict,
    budget: int,
) -> AsyncIterator[ChatToolStep | ChatParagraph | ChatResponse]:
    exact = exact_request(request.question)
    case = None if exact else parse_case(request.question)
    if not exact and not case:
        return
    status = isinstance(exact, StatusArguments)
    articles = []
    if isinstance(exact, ArticleArguments):
        articles = [exact]
    elif case:
        articles = [
            ArticleArguments(document=name, article=label) for name, label in case.basis
        ]
    if len(articles) > budget or not budget:
        return
    # get_basis_articles is the same bounded batch used by the calculator. There
    # is no second, unaccounted retrieval or model fallback on a missing basis.
    step = ChatToolStep(
        id="basis",
        state="running",
        tool="get_document_status" if status else "get_article",
        target=exact.document if exact else articles[0].document,
    )
    start = perf_counter()
    trace.update(
        route="verified_lookup",
        model_calls=0,
        reasoning_effort=None,
        tool_calls=1,
        budget=budget,
    )
    yield step
    if isinstance(exact, StatusArguments):
        rows = [
            await get_document_status(exact, request.document_ids, session, context)
        ]
    else:
        rows = await get_basis_articles(
            articles, request.document_ids, session, context
        )
    trace["tools"].append(
        dict(
            name=step.tool,
            tool_id=step.id,
            batch_size=len(rows),
            elapsed_ms=round((perf_counter() - start) * 1000, 2),
        )
    )
    evidence = TurnEvidence()
    for row in rows:
        if row.get("error") or row.get("truncated") or not row.get("evidence"):
            break
        # Only the requested version, not any related/repealed versions.
        evidence.record(
            {"evidence": row["evidence"][:1] if status else row["evidence"]}
        )
    else:
        builder = CitationBuilder(context, session, request.document_ids)
        loaded = await builder.load_sources(set(evidence.by_original))
        if loaded and len(loaded) == len(evidence.by_original):
            rendered = _compose(exact, case, builder, loaded, evidence, context, trace)
            if rendered:
                paragraph, checks = rendered
                review = review_evidence(paragraph.citations, [], as_of=context.as_of)
                trace["total_ms"] = round((perf_counter() - start) * 1000, 2)
                yield step.model_copy(
                    update={
                        "state": "completed",
                        "summary": f"已核对 {len(paragraph.citations)} 条依据",
                    }
                )
                yield paragraph
                yield ChatResponse(
                    as_of=context.as_of,
                    status="partial"
                    if any(c.state in ("conflict", "insufficient") for c in checks)
                    else "answered",
                    answer=paragraph.text,
                    citations=paragraph.citations,
                    verified=paragraph.verified,
                    evidence_review=review,
                    checks=checks,
                )
                return
    yield step.model_copy(
        update={"state": "failed", "summary": "未能完整核对所需版本和条文"}
    )
    yield insufficient()


def _compose(
    exact: ArticleArguments | StatusArguments | None,
    case: RegulatoryCase | None,
    builder: CitationBuilder,
    loaded: dict[EvidenceId, ChatReference | ChatVersionReference],
    evidence: TurnEvidence,
    context: ChatContext,
    trace: dict,
) -> tuple[ChatParagraph, list[AnswerCheck]] | None:
    refs = evidence.by_alias
    for alias, key in refs.items():
        source = loaded[key]
        prior = evidence.sources[alias]
        if (
            str(source.version.id) != prior["version_id"]
            or str(source.document.id) != prior["document_id"]
            or source.document.title != prior["document"]
            or (exact and source.document.title != exact.document)
        ):
            return None
        if isinstance(source, ChatVersionReference):
            if (
                not isinstance(exact, StatusArguments)
                or not prior["requested_version_found"]
                or any(
                    prior.get(k) != value
                    for k, value in source.version.model_dump(
                        mode="json", exclude={"id"}
                    ).items()
                )
            ):
                return None
            paragraph = builder.render(None, refs, loaded)
            if not paragraph or not paragraph.citations:
                return None
            conflict = prior.get("date_status_conflict")
            known = source.version.validity_status != "unknown" and not conflict
            if known:
                paragraph.verified = VerifiedSummary(
                    kind="status", title="库内登记时效"
                )
            check = AnswerCheck(
                subject="库内登记时效",
                state="verified"
                if known
                else "conflict"
                if conflict
                else "insufficient",
                detail="仅核对所问版本的登记状态，不据此判断具体业务是否适用。"
                if known
                else (
                    "登记日期与时效状态冲突，请查原文核实。"
                    if conflict
                    else "登记状态不明，无法确认是否有效。"
                ),
                citations=[builder.last_numbers[alias]],
            )
            return paragraph, [check]
        if (
            not _current(source, context)
            or source.content.strip() != prior["content"]
            or source.article != prior["article"]
            or source.version.document_number != prior["document_number"]
            or source.version.version_note != prior["version"]
            or source.version.validity_status != prior["validity_status"]
            or source.version.model_dump(mode="json")["effective_date"]
            != prior["effective_date"]
        ):
            return None
    decision = None
    if case:
        decision = case.bind(evidence.sources, as_of=context.as_of)
        if not decision:
            return None
        text = decision.markdown()
        if set(re.findall(r"\[\[(e[0-9a-f]{16})\]\]", text)) != set(refs):
            return None
        trace["decision"] = decision.model_dump(mode="json")
        summary = VerifiedSummary(
            kind="decision", title=decision.title, metrics=decision.metrics
        )
    else:
        if len(refs) != 1 or not isinstance(exact, ArticleArguments):
            return None
        alias = next(iter(refs))
        source = loaded[refs[alias]]
        content = source.content.strip()
        if article_label(source.article) != exact.article or re.search(
            r"公式(?:如下|为)?[：:]\Z|```|~~~|\[|[<>]|!\(|\$|^\s*#{1,6}\s",
            content,
            re.MULTILINE,
        ):
            return None
        text = f"《{exact.document}》{source.article}原文[[{alias}]]\n\n" + "\n".join(
            "> " + line for line in content.splitlines()
        )
        summary = VerifiedSummary(
            kind="article",
            title=source.article,
            metrics=_quoted_floors(source, evidence, context),
        )

    def render(numbers, _versions):
        return re.sub(
            r"\[\[(e[0-9a-f]{16})\]\]", lambda match: f"[{numbers[match[1]]}]", text
        )

    paragraph = builder.render(render, refs, loaded)
    if not paragraph or not paragraph.citations:
        return None
    paragraph.verified = summary
    if decision:
        checks = decision.checks(builder.last_numbers)
        return (paragraph, checks) if checks else None
    return paragraph, [
        AnswerCheck(
            subject=summary.title + "原文",
            state="verified",
            detail="已核对库内原文和条号，未判断具体业务的适用性。",
            citations=[builder.last_numbers[alias]],
        )
    ]
