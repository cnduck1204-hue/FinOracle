"""Closed, single-intent requests only. No model draft enters this path."""

import re
from collections.abc import AsyncIterator
from dataclasses import dataclass
from time import perf_counter

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent import capital_review, financial_calculators
from app.agent.articles import ArticleArguments, article_label, get_basis_articles
from app.agent.citations import (
    CitationBuilder,
    EvidenceId,
    insufficient,
    review_evidence,
)
from app.agent.claim_review import Review
from app.agent.context import ChatContext
from app.agent.delivery import TurnEvidence, _deliver_review
from app.agent.regulations import StatusArguments, get_document_status
from app.agent.regulatory_decisions import RegulatoryCase, parse_case
from app.agent.regulatory_evidence import verified_basis
from app.agent.version_diff import CompareVersionsArguments, compare_versions_tool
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

_PREFIX = r"(?:请)?(?:查询|查阅|列出|显示|给出|提供|问|查)?"
# A notice can name an enclosed regulation. A greedy 《.+》 would also consume
# two different documents and the question between them. Preserve title spaces.
_CHAR = r"\u3400-\u9fffA-Za-z0-9（）()·、—〔〕"
_TITLE = rf"《([{_CHAR}](?:[{_CHAR} ]|《[{_CHAR} ]{{2,146}}》){{0,148}}[{_CHAR}])》"
_SPACE = r"[ 　]{0,4}"
# The general lookup normalizer is intentionally permissive for retrieval;
# never turn malformed labels (e.g. 第十十条) into verified quotations.
_DIGIT = r"[一二三四五六七八九]"
_TENS = rf"{_DIGIT}?十{_DIGIT}?"
_HUNDREDS = rf"{_DIGIT}百(?:{_DIGIT}十{_DIGIT}?|[零〇]{_DIGIT})?"
_THOUSANDS = rf"{_DIGIT}千(?:{_HUNDREDS}|[零〇](?:{_TENS}|{_DIGIT}))?"
_NUMBER = rf"(?:[0-9０-９]{{1,8}}|{_DIGIT}|{_TENS}|{_HUNDREDS}|{_THOUSANDS})"
_LABEL = rf"第{_SPACE}{_NUMBER}{_SPACE}条(?:之(?:[0-9０-９]{{1,3}}|{_DIGIT}|{_TENS}))?"
_ARTICLE = re.compile(
    _PREFIX
    + _TITLE
    + _SPACE
    + rf"({_LABEL}(?:{_SPACE}[、及和与]{_SPACE}{_LABEL}){{0,3}}){_SPACE}"
    + r"(?:的)?(原文|全文|内容|规定了什么|是怎么规定的|怎么规定的|具体内容是什么|原文是什么)?[。？?]?"
)
_STATUS = re.compile(
    _PREFIX
    + r"《([\u3400-\u9fffA-Za-z0-9（）()·、]{2,150})》"
    + r"(?:[（(]?(\d{4}年?版)[）)]?)?(?:的)?(?:目前|现在|当前)?(?:时效|有效性|时效状态|是否仍然有效|是否仍有效|是否有效|还有效吗|是否现行有效|是否已废止)[。？?]?"
)


@dataclass(frozen=True)
class _LiteralList:
    document: str
    labels: tuple[str, ...]


_Exact = ArticleArguments | _LiteralList | StatusArguments


def exact_request(question: str) -> _Exact | None:
    # Accept literal title + article locators without book-title punctuation.
    bare = re.fullmatch(
        rf"([一-龥]{{4,100}}(?:办法|条例|规定|细则|规则|准则|指引|通知|意见|法))\s*({_LABEL})(原文|全文|内容)?[？?。]?",
        question,
    )
    if bare and not bare[1].startswith(("查", "请", "根据", "关于", "依据")):
        question = f"《{bare[1]}》{bare[2]}{bare[3] or ''}"
    if match := _ARTICLE.fullmatch(question):
        if len(match[1]) > 150:
            return None
        labels = []
        for part in re.split(r"[、及和与]", match[2]):
            label = article_label(part)
            if not label or label in labels:
                return None
            labels.append(label)
        if len(labels) == 1:
            return ArticleArguments(document=match[1], article=labels[0])
        # A bare list may imply comparison. Require a literal quotation request.
        if match[3] in ("原文", "全文"):
            return _LiteralList(match[1], tuple(labels))
        return None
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


_EDITION = r"(?:\d{4}年?(?:修订|发布|修正|施行|旧|新)?版|新版|旧版|现行版|归档版|历史版)(?:[（(][^（）()]{1,24}[）)])?"
_COMPARE = re.compile(
    rf"(?:请)?(?:比较|对比|对照){_TITLE}(?P<versions>新旧版|{_EDITION}(?:和|与|、|及){_EDITION})"
    rf"[,，]?在?(?P<articles>{_LABEL}(?:(?:和|与|、|及){_LABEL}){{0,7}})"
    r"(?:上)?(?:的)?(?:有什么变化|有何变化|变化|差异|区别|原文)?[？?。]?"
)


async def _article_comparison(
    request: ChatRequest,
    session: AsyncSession,
    context: ChatContext,
    match: re.Match[str],
) -> tuple[list[ChatParagraph], ChatResponse]:
    """Serve a closed comparison from scoped version receipts, without a model draft."""
    years = set(re.findall(r"(\d{4})(?=年|版)", match["versions"]))
    result = await compare_versions_tool(
        CompareVersionsArguments(document=match[1]),
        request.document_ids,
        session,
        context,
        question=match["articles"],
        edition_years=years,
    )
    if (
        result.get("error")
        or not result.get("version_evidence_id")
        or result.get("base_document") != result.get("document")
    ):
        return [], insufficient()
    versions = [result[key] for key in ("base_version", "target_version")]
    dates = [v["published_date"] or v["version_note"] or "" for v in versions]
    if not years.issubset({d[:4] for d in dates}) or not all(dates):
        return [], insufficient()
    if any(re.search(r"[<>\[\]`|\n]", part) for part in (*dates, result["document"])):
        return [], insufficient()
    evidence = TurnEvidence()
    data = evidence.record(result)
    ref = data["version_evidence_id"]
    summary = data["summary"]
    lines = [
        f"《{data['document']}》按条号对照，旧版（{dates[0]}）共 {summary['total_base']} 条，新版（{dates[1]}）共 {summary['total_target']} 条。条号相同不代表内容对应。[[{ref}]]"
    ]
    checks = []
    for change in data["changes"]:
        label = change["article"]
        kind = {
            "added": "新版新增该条号",
            "removed": "新版删除该条号",
            "modified": "内容有变化",
            "unchanged": "内容未变",
        }[change["change_type"]]
        lines.append(f"### {label} · {kind}")
        for field, edition in (("base_content", "旧版"), ("target_content", "新版")):
            if field not in change:
                continue
            body = " ".join(change[field].split())
            if re.search(r"[<>\[\]`]", body):
                return [], insufficient()
            body = body.replace("|", "\\|")
            if change.get(field + "_truncated"):
                body += "…（节选）"
            marker = (
                change.get("evidence_id", ref) if field == "target_content" else ref
            )
            lines.append(f"**{edition}** {body}[[{marker}]]")
    for article in data["missing_articles"]:
        detail = f"未在两版中定位到{article}，无法对照。"
        lines.append(detail)
        checks.append((article, "insufficient", detail, ()))
    citations = CitationBuilder(context, session, request.document_ids)
    sources = await citations.load_sources(set(evidence.by_alias.values()))
    if evidence.by_alias[ref] not in sources:
        return [], insufficient()
    return _deliver_review(
        Review("\n\n".join(lines), checks), evidence, citations, sources, context
    )


_DATE_NAME = r"《([^《》]{2,150})》(?:[（(](\d{4}年第\d+号令?)[）)])?"
_DATE_TERM = r"(?:公布|发布|颁布|修订|修正|施行|生效)(?:日期|时间|日)?"
_DATE_CLAUSE = (
    rf"(?:在?(?:知识)?库(?:里|中)?(?:记录|登记)?的?)?"
    rf"(?:(?:有没有|是否(?:已)?)(?:登记|记录|标注)(?:了)?|)"
    rf"(?:{_DATE_TERM}(?:[、及和与/]{_DATE_TERM})*(?:[、及和与](?:当前)?(?:库内)?(?:时效|有效性)(?:登记)?(?:状态)?)?|(?:当前)?(?:库内)?(?:时效|有效性)(?:登记)?(?:状态)?)"
    r"(?:各|分别)?(?:是什么|是哪天|是多少|是何时|何时|如何|吗|没有|为空)?[？?。]?"
)
_DATE_QUERY = re.compile(
    rf"(?:截至(\d{{4}}年\d{{1,2}}月\d{{1,2}}日)[，,]?)?{_PREFIX}{_DATE_NAME}(?:(?:与|和|、|及){_DATE_NAME}){{0,3}}的?"
    rf"(?:{_DATE_CLAUSE}){{1,4}}"
)


async def _quick_calc_review(
    request: ChatRequest,
    session: AsyncSession,
    context: ChatContext,
    kind: str,
    params: dict,
) -> tuple[list[ChatParagraph], ChatResponse]:
    if kind == "insurance_alm":
        art = "第二十九条" if params["insurer_type"] == "property" else "第三十条"
        basis_reqs = [
            ArticleArguments(document=financial_calculators.ALM_DOC, article=art)
        ]
        require_current = False
    elif kind == "statutory_reserve":
        art = "第二百一十四条" if params.get("convert_to_capital") else "第二百一十条"
        basis_reqs = [
            ArticleArguments(document=financial_calculators.COMPANY_LAW, article=art)
        ]
        require_current = True
    else:
        basis_reqs = [
            ArticleArguments(document=capital_review.BANK, article=a)
            for a in financial_calculators.RWA_ARTICLES
        ]
        require_current = True
    rows = await get_basis_articles(basis_reqs, request.document_ids, session, context)
    evidence = TurnEvidence()
    for row in rows:
        if row.get("error") or row.get("truncated"):
            return [], insufficient()
        evidence.record(row)
    builder = CitationBuilder(context, session, request.document_ids)
    loaded = await builder.load_sources(set(evidence.by_original))
    for ref, alias in evidence.by_original.items():
        src = loaded.get(ref)
        prior = evidence.sources[alias]
        if (
            not src
            or isinstance(src, ChatVersionReference)
            or str(src.version.id) != prior["version_id"]
            or str(src.document.id) != prior["document_id"]
            or src.document.title != prior["document"]
            or src.content.strip() != prior["content"]
            or src.article != prior["article"]
            or (require_current and not _current(src, context))
        ):
            return [], insufficient()
    if kind == "insurance_alm":
        rendered = financial_calculators.render_alm_review(
            params, evidence.sources, context.as_of
        )
    elif kind == "statutory_reserve":
        rendered = financial_calculators.render_statutory_reserve_review(
            params, evidence.sources, context.as_of
        )
    else:
        rendered = financial_calculators.render_rwa_review(
            params, evidence.sources, context.as_of
        )
    if not rendered:
        return [], insufficient()
    text, check_specs, summary = rendered
    paragraphs, response = _deliver_review(
        Review(text, check_specs), evidence, builder, loaded, context
    )
    if paragraphs and summary:
        paragraphs[0].verified = summary
        response.verified = summary
        paragraphs[0].with_review(response)
    return paragraphs, response


async def _quick_metrics(
    request: ChatRequest,
    session: AsyncSession,
    context: ChatContext,
    amounts,
    dates: list[tuple[str, str]],
) -> tuple[list[ChatParagraph], ChatResponse]:
    evidence = TurnEvidence()
    if amounts:
        rows = await get_basis_articles(
            [
                ArticleArguments(document=capital_review.BANK, article=a)
                for a in capital_review.RATIO_ARTICLES
            ],
            request.document_ids,
            session,
            context,
        )
        for row in rows:
            if row.get("error") or row.get("truncated"):
                return [], insufficient()
            evidence.record(row)
    else:
        for title, number in dates:
            row = await get_document_status(
                StatusArguments(document=title), request.document_ids, session, context
            )
            items = row.get("evidence", [])
            if (
                not items
                or items[0]["document"] != title
                or (
                    number
                    and number.removesuffix("令")
                    not in (items[0].get("document_number") or "")
                )
            ):
                return [], insufficient()
            evidence.record({"evidence": items[:1]})
    builder = CitationBuilder(context, session, request.document_ids)
    loaded = await builder.load_sources(set(evidence.by_original))
    for ref, alias in evidence.by_original.items():
        src = loaded.get(ref)
        prior = evidence.sources[alias]
        if (
            not src
            or str(src.version.id) != prior["version_id"]
            or str(src.document.id) != prior["document_id"]
        ):
            return [], insufficient()
        if src.document.title != prior["document"]:
            return [], insufficient()
        if not amounts and any(
            prior.get(k) != v
            for k, v in src.version.model_dump(mode="json", exclude={"id"}).items()
        ):
            return [], insufficient()
        if amounts and (
            not _current(src, context)
            or src.content.strip() != prior["content"]
            or src.article != prior["article"]
            or src.version.version_note != prior["version"]
            or str(src.version.effective_date) != prior["effective_date"]
        ):
            return [], insufficient()
    if amounts:
        trial = capital_review.joint_ratios(
            request.question, amounts, evidence.sources, context.as_of
        )
        if not trial:
            return [], insufficient()
        text, metrics = trial
        review = Review(
            text,
            [
                (
                    "算式及门槛",
                    "verified",
                    "按题设分项复算，未核实报表真实性。",
                    tuple(evidence.sources),
                )
            ],
        )
        paragraphs, response = _deliver_review(
            review, evidence, builder, loaded, context
        )
        if paragraphs and metrics:
            summary = VerifiedSummary(
                kind="decision", title="按输入金额分项试算", metrics=metrics
            )
            paragraphs[0].verified = summary
            response.verified = summary
            paragraphs[0].with_review(response)
        return paragraphs, response

    def render_dates(numbers, versions):
        lines = []
        for marker, key in evidence.by_alias.items():
            version = loaded[key].version
            stmt = versions[marker]
            if not version.published_date:
                stmt += "登记公布日未登记。"
            if not version.effective_date:
                stmt += "库内未登记生效日期（为空）。"
            elif version.effective_date <= context.as_of:
                stmt += f"截至 {context.as_of.isoformat()} 已过登记施行日期。"
            lines.append(f"{stmt}[{numbers[marker]}]")
        return "\n\n".join(lines)

    paragraph = builder.render(
        render_dates, evidence.by_alias, loaded, preserve_structure=True
    )
    if not paragraph:
        return [], insufficient()
    return [paragraph], ChatResponse(
        status="answered",
        answer=paragraph.text,
        citations=paragraph.citations,
        as_of=context.as_of,
        evidence_review=review_evidence(paragraph.citations, [], as_of=context.as_of),
    )


async def verified_lookup(
    request: ChatRequest,
    session: AsyncSession,
    context: ChatContext,
    trace: dict,
    budget: int,
) -> AsyncIterator[ChatToolStep | ChatParagraph | ChatResponse]:
    amounts = capital_review.ratio_inputs(request.question)
    clean = "".join(request.question.split())
    date_match = _DATE_QUERY.fullmatch(clean)
    dates = (
        re.findall(_DATE_NAME, clean)
        if date_match
        and date_match[1] in (None, context.as_of.strftime("%Y年%m月%d日"))
        else []
    )
    if (amounts and budget >= len(capital_review.RATIO_ARTICLES)) or (
        dates and budget >= len(dates)
    ):
        start = perf_counter()
        step = ChatToolStep(
            id="lookup",
            state="running",
            tool="calculate_regulatory_ratio" if amounts else "get_document_status",
            target=capital_review.BANK if amounts else "、".join(t for t, _ in dates),
        )
        yield step
        paragraphs, response = await _quick_metrics(
            request, session, context, amounts, dates
        )
        elapsed = round((perf_counter() - start) * 1000, 2)
        trace.update(
            route="verified_lookup",
            model_calls=0,
            tool_calls=1,
            budget=budget,
            total_ms=elapsed,
        )
        trace["tools"].append(dict(name=step.tool, elapsed_ms=elapsed))
        yield step.model_copy(
            update={
                "state": "completed" if paragraphs else "failed",
                "summary": "已核对原文" if paragraphs else "依据不足",
            }
        )
        for paragraph in paragraphs:
            yield paragraph
        yield response
        return
    for calc_kind, target_name, parser, min_budget in (
        (
            "insurance_alm",
            financial_calculators.ALM_DOC,
            financial_calculators.parse_alm_question,
            1,
        ),
        (
            "statutory_reserve",
            financial_calculators.COMPANY_LAW,
            financial_calculators.parse_statutory_reserve_question,
            1,
        ),
        (
            "rwa_weight",
            capital_review.BANK,
            financial_calculators.parse_rwa_question,
            len(financial_calculators.RWA_ARTICLES),
        ),
    ):
        if budget >= min_budget and (params := parser(request.question)):
            start = perf_counter()
            step = ChatToolStep(
                id="calc",
                state="running",
                tool="calculate_regulatory_ratio",
                target=target_name,
            )
            yield step
            paragraphs, response = await _quick_calc_review(
                request, session, context, calc_kind, params
            )
            elapsed = round((perf_counter() - start) * 1000, 2)
            trace.update(
                route="verified_lookup",
                model_calls=0,
                tool_calls=1,
                budget=budget,
                total_ms=elapsed,
            )
            trace["tools"].append(dict(name=step.tool, elapsed_ms=elapsed))
            yield step.model_copy(
                update={
                    "state": "completed" if paragraphs else "failed",
                    "summary": "已按原文精确测算" if paragraphs else "依据不足",
                }
            )
            for paragraph in paragraphs:
                yield paragraph
            yield response
            return
    comparison = _COMPARE.fullmatch(re.sub(r"\s+", "", request.question))
    if budget and comparison:
        start = perf_counter()
        step = ChatToolStep(
            id="diff",
            state="running",
            tool="compare_document_versions",
            target=comparison[1],
        )
        yield step
        paragraphs, response = await _article_comparison(
            request, session, context, comparison
        )
        elapsed = round((perf_counter() - start) * 1000, 2)
        trace.update(
            route="verified_lookup",
            model_calls=0,
            tool_calls=1,
            budget=budget,
            total_ms=elapsed,
        )
        trace["tools"].append(dict(name=step.tool, elapsed_ms=elapsed))
        yield step.model_copy(
            update={
                "state": "completed" if paragraphs else "failed",
                "summary": "已核对版本条文" if paragraphs else "无法确认所选版本",
            }
        )
        for paragraph in paragraphs:
            yield paragraph
        yield response
        return
    exact = exact_request(request.question)
    case = None if exact else parse_case(request.question)
    if not exact and not case:
        return
    status = isinstance(exact, StatusArguments)
    articles = []
    if isinstance(exact, ArticleArguments):
        articles = [exact]
    elif isinstance(exact, _LiteralList):
        articles = [
            ArticleArguments(document=exact.document, article=label)
            for label in exact.labels
        ]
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
                response = ChatResponse(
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
                yield paragraph.with_review(response)
                yield response
                return
    yield step.model_copy(
        update={"state": "failed", "summary": "未能完整核对所需版本和条文"}
    )
    yield insufficient()


def _literal_text(source: ChatReference, label: str) -> str | None:
    content = source.content.strip()
    if (
        not re.fullmatch(_LABEL, source.article)
        or article_label(source.article) != label
    ):
        return None
    # Some parsers retain the heading and others omit it. A heading which
    # contradicts the indexed article cannot support a verified quotation.
    heading = re.match(rf"({_LABEL})(?=\s|$)", content)
    if heading and (
        article_label(heading[1]) != label or heading.end() == len(content)
    ):
        return None
    if re.search(
        r"公式(?:如下|为)?[：:]\Z|```|~~~|\[|[<>]|!\(|\$|^\s*#{1,6}\s",
        content,
        re.MULTILINE,
    ):
        return None
    return "\n".join("> " + line for line in content.splitlines())


def _compose(
    exact: _Exact | None,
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
        if not isinstance(exact, (ArticleArguments, _LiteralList)):
            return None
        labels = exact.labels if isinstance(exact, _LiteralList) else (exact.article,)
        # One complete, distinct chunk per requested article, in request order.
        # Do not publish a verified prefix if even the last article is missing.
        identities = {(s.document.id, s.version.id) for s in loaded.values()}
        if len(refs) != len(labels) or len(identities) != 1:
            return None
        quotes = []
        titles = {}
        metrics = []
        for (alias, key), label in zip(refs.items(), labels, strict=True):
            source = loaded[key]
            quoted = _literal_text(source, label)
            if not quoted:
                return None
            if len(labels) == 1:
                metrics = _quoted_floors(source, evidence, context)
            titles[alias] = source.article
            quotes.append(
                f"《{exact.document}》{source.article}原文[[{alias}]]\n\n{quoted}"
            )
        text = "\n\n".join(quotes)
        summary = VerifiedSummary(
            kind="article",
            title="、".join(titles.values()),
            metrics=metrics,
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
            subject=title + "原文",
            state="verified",
            detail="已核对库内原文和条号，未判断具体业务的适用性。",
            citations=[builder.last_numbers[alias]],
        )
        for alias, title in titles.items()
    ]
