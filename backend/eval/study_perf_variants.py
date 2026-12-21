"""Offline variants, never imported by the application. No model or I/O here."""

import re
from unicodedata import normalize

from app.agent import verified_lookup as lookup
from app.agent.articles import ArticleArguments
from app.agent.regulatory_evidence import BANK, verified_basis
from app.schemas.chat import ChatParagraph, ChatResponse

_original_exact = lookup.exact_request
_original_compose = lookup._compose

# A deliberately closed positive control, not an intent classifier. Additional
# editions, exceptions, calculations and requests for advice stay on normal DSH.
_INTENT = re.compile(
    r"(?:请问)?《商业银行资本管理办法》第(?:26|二十六)条(?:的)?"
    r"(?:最低资本要求|各级资本充足率最低要求)(?:分别)?是多少[?？]?"
)


class MinimumQuote(ArticleArguments):
    pass


def narrow_request(question):
    if _INTENT.fullmatch(question):
        return MinimumQuote(document=BANK, article="第二十六条")
    return _original_exact(question)


def compose_quote(exact, case, builder, loaded, evidence, context, trace):
    # Preserve the incumbent's publication, scope, identity, re-read, article,
    # markup and current-date guards. Only tighten acceptance on the new branch.
    rendered = _original_compose(exact, case, builder, loaded, evidence, context, trace)
    if not rendered or not isinstance(exact, MinimumQuote):
        return rendered
    # ArticleArguments normalizes the query to 第26条, not the edition label.
    label = "第二十六条"
    basis = verified_basis(BANK, (label,), evidence.sources, context.as_of)
    paragraph, checks = rendered
    if not basis or not paragraph.verified or len(paragraph.citations) != 1:
        return None
    source = evidence.sources[basis.references[label]]
    if source.get("document_number") != "国家金融监督管理总局令2023年第4号":
        return None
    text = "".join(normalize("NFKC", source["content"]).split())
    metrics = re.findall(r"\([一二三]\)([^()。]+?)不得低于(\d+%)。", text)
    if [label for label, _ in metrics] != [
        "核心一级资本充足率",
        "一级资本充足率",
        "资本充足率",
    ]:
        return None
    paragraph.verified.metrics = [(label, "≥" + value) for label, value in metrics]
    return paragraph, checks


def pack_tail(parts: list[ChatParagraph], result: ChatResponse) -> list[ChatParagraph]:
    """After review only. Keep the first checkpoint; cap later frames at 3 parts."""
    if (
        len(parts) < 3
        or result.status != "answered"
        or result.checks
        or result.verified
        or not result.evidence_review
        or result.evidence_review.state != "linked"
        or any(
            p.verified or not p.citations or re.search(r"```|~~~", p.text)
            for p in parts
        )
        or [c for p in parts for c in p.citations] != result.citations
        or "\n\n".join(p.text for p in parts) != result.answer
    ):
        return parts
    packed = parts[:1]
    for i in range(1, len(parts), 3):
        group = parts[i : i + 3]
        item = ChatParagraph(
            text="\n\n".join(p.text for p in group),
            citations=[c for p in group for c in p.citations],
        )
        if len(item.model_dump_json().encode()) > 24_576:
            return parts
        packed.append(item)
    return packed
