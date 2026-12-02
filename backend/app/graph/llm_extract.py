"""模型通读条文：补出规则没想到的关系，并复核规则对关系类型的判断。

规则抽取（extract.py）按固定的写法找关系，宁可漏连也不乱连。真实库里常遇到它没想到的写法：括号被
OCR 识别错乱的“同时废止”、没有书名号的引用、带通知外壳的名称……这里让大模型逐段阅读条文，列出
每段里提到的其他制度和关系，再与规则的结果合并。

模型只是读者，不能凭空产生结论：

- 每条关系必须附上原文里连续的一小段（quote），名称和文号也必须出现在该段原文里，对不上的整条丢弃；
- 确信程度为低的丢弃；已有的规则关系，只有模型“高”确信时才改写类型；
- 规则与模型判断同一处原文时，以模型为准；模型没有读到的地方，规则的更强结论不会被降级；
- 本文件只含不依赖网络和数据库的纯函数，调用模型见 ``RelationJudge.extract_references``。
"""

import re
import unicodedata
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.graph.extract import (
    AMENDS,
    BASED_ON,
    CITES,
    MAX_OCCURRENCES,
    MAX_RELATIONS,
    REPEALS,
    ExtractedRelation,
    Occurrence,
    quotes_other_regulations,
)
from app.graph.normalize import canonical_key, extract_number, is_generic
from app.rag.parsing.text_utils import compact

_RANK = {REPEALS: 4, AMENDS: 3, BASED_ON: 2, CITES: 1}  # 与 extract 中的强弱一致
# 模型采纳的关系置信度：明确写出的与需要推断的
CONFIDENCE = {"high": 80, "medium": 55}
_NUMBER_BONUS = 5
# 名称至少这么长，才按“是某个已有名称的结尾”判断为简称
_ALIAS_MIN_KEY = 6
_EXCERPT_BEFORE = 40
_EXCERPT_AFTER = 70
# 一次请求里的原文总字数与段数上限
BATCH_CHARS = 1800
BATCH_SEGMENTS = 6

# 没有书名号、文号和这些字眼的段落几乎不可能提到别的制度，不必问模型
_WORTH_ASKING = re.compile(
    r"《|〔|\[\s*\d{4}\s*\]|废止|失效|停止执行|不再执行|修订|修改|取代|替代|令第|号令"
)

Certainty = Literal["high", "medium", "low"]
ReferenceType = Literal["cites", "based_on", "amends", "repeals"]


class LlmReference(BaseModel):
    """模型回答里的一条引用，尚未核对原文。"""

    model_config = ConfigDict(extra="ignore")

    chunk: int
    title: str = Field(min_length=2, max_length=200)
    number: str | None = Field(default=None, max_length=100)
    relation_type: ReferenceType
    quote: str = Field(min_length=2, max_length=300)
    certainty: Certainty


@dataclass(frozen=True, slots=True)
class LlmMention:
    """核对过原文的一处引用。chunk_index 是切片在版本里的顺序号。"""

    chunk_index: int
    title: str
    # 规范化后的文号（见 normalize.extract_number），没有时为 None
    number: str | None
    relation_type: str
    quote: str
    certainty: str


def worth_asking(text: str) -> bool:
    return _WORTH_ASKING.search(text) is not None


def batches(
    texts: Sequence[str],
    *,
    limit: int = BATCH_CHARS,
    segments: int = BATCH_SEGMENTS,
) -> list[list[int]]:
    """把值得问的切片按顺序分组，每组的字数和段数都有上限；相邻的切片尽量在同一次请求里。"""
    groups: list[list[int]] = []
    current: list[int] = []
    size = 0
    for index, text in enumerate(texts):
        if not worth_asking(text):
            continue
        if current and (size + len(text) > limit or len(current) >= segments):
            groups.append(current)
            current, size = [], 0
        current.append(index)
        size += len(text)
    if current:
        groups.append(current)
    return groups


def _squash(text: str) -> str:
    return compact(unicodedata.normalize("NFKC", text))


def verify(
    chunk_index: int,
    reference: LlmReference,
    text: str,
    *,
    own_keys: frozenset[str],
    own_numbers: frozenset[str],
) -> LlmMention | None:
    """核对模型的一条引用：名称和原文片段必须真的出现在该段原文里，且不是本制度自己。"""
    if reference.certainty == "low":
        return None
    haystack = _squash(text)
    title = reference.title.strip().strip("《》").strip()
    if not title or _squash(title) not in haystack:
        return None
    if _squash(reference.quote) not in haystack:
        return None
    key = canonical_key(title)
    if not key or is_generic(key) or key in own_keys:
        return None
    number = None
    if reference.number and _squash(reference.number) in haystack:
        number = extract_number(reference.number)
    if number is not None and number in own_numbers:
        return None
    return LlmMention(
        chunk_index=chunk_index,
        title=title,
        number=number,
        relation_type=reference.relation_type,
        quote=reference.quote.strip(),
        certainty=reference.certainty,
    )


def supports(text: str, mention: LlmMention) -> bool:
    """这段原文是否仍然含有模型引用的片段；切片与读取时不一致（重新解析过）就不能用。"""
    return _squash(mention.quote) in _squash(text)


def _excerpt(text: str, quote: str) -> str:
    position = text.find(quote)
    if position < 0:
        return quote
    return text[
        max(0, position - _EXCERPT_BEFORE) : position + len(quote) + _EXCERPT_AFTER
    ]


def _guard(relation_type: str, own_title: str) -> str:
    """“关于修改部分规章的决定”正文附有被修改规章的全文，里面的“同时废止”不是决定本身的废止。"""
    if relation_type == REPEALS and quotes_other_regulations(own_title):
        return CITES
    return relation_type


def _strongest(mentions: Sequence[LlmMention]) -> LlmMention:
    return max(
        mentions,
        key=lambda item: (item.certainty == "high", _RANK[item.relation_type]),
    )


def _occurrences(
    mentions: Sequence[LlmMention],
    own_title: str,
    chunk_ids: Sequence[int | None],
    texts: Sequence[str],
) -> tuple[Occurrence, ...]:
    return tuple(
        Occurrence(
            chunk_ids[item.chunk_index],
            _guard(item.relation_type, own_title),
            None,
            _excerpt(texts[item.chunk_index], item.quote)[:200],
        )
        for item in sorted(mentions, key=lambda item: item.chunk_index)
    )[:MAX_OCCURRENCES]


def merge_mentions(
    extracted: Sequence[ExtractedRelation],
    mentions: Sequence[LlmMention],
    *,
    own_title: str,
    chunk_ids: Sequence[int | None],
    texts: Sequence[str],
) -> list[ExtractedRelation]:
    """把模型读出的引用并入规则的结果：补上规则漏掉的，改正规则判错的类型。

    ``chunk_ids`` 与 ``texts`` 按切片顺序一一对应，mention.chunk_index 指向其中的位置。
    """
    mentions = [
        mention
        for mention in mentions
        if mention.chunk_index < len(texts)
        and supports(texts[mention.chunk_index], mention)
    ]
    by_key = {item.target_key: item for item in extracted}
    by_number = {item.target_number: item for item in extracted if item.target_number}

    groups: dict[str, list[LlmMention]] = defaultdict(list)
    existing_for: dict[str, ExtractedRelation] = {}
    for mention in mentions:
        key = canonical_key(mention.title)
        found = by_key.get(key) or (mention.number and by_number.get(mention.number))
        if found:
            key = found.target_key
            existing_for[key] = found
        groups[key].append(mention)

    result = {item.target_key: item for item in extracted}
    # 名称长的先处理：条文里的简称（“公司治理准则”）排在全称（“银行保险机构公司治理准则”）之后
    for key, group in sorted(groups.items(), key=lambda item: -len(item[0])):
        best = _strongest(group)
        new_type = _guard(best.relation_type, own_title)
        evidence = chunk_ids[best.chunk_index]
        excerpt = _excerpt(texts[best.chunk_index], best.quote)[:600]

        existing = existing_for.get(key)
        if existing is None and len(key) >= _ALIAS_MIN_KEY:
            # 简称：恰好只有一部已有关系的名称以它结尾，就是同一部制度的另一种写法
            owners = [other for other in result if other != key and other.endswith(key)]
            if len(owners) == 1:
                key = owners[0]
                existing = result[key]
        if existing is None:
            number = next((item.number for item in group if item.number), None)
            result[key] = ExtractedRelation(
                relation_type=new_type,
                target_title=best.title,
                target_key=key,
                target_number=number,
                article=None,
                chunk_id=evidence,
                excerpt=excerpt,
                mentions=len(group),
                confidence=min(
                    99,
                    CONFIDENCE[best.certainty] + (_NUMBER_BONUS if number else 0),
                ),
                regulation_like=True,
                occurrences=_occurrences(group, own_title, chunk_ids, texts),
                method="llm",
            )
            continue

        if best.certainty != "high" or new_type == existing.relation_type:
            continue
        # 模型判断得比规则更强，或者两者读的是同一段原文：以模型为准。
        # 模型没读到规则所依据的那段，就不能用较弱的结论推翻规则。
        if _RANK[new_type] < _RANK[existing.relation_type] and (
            evidence is None or evidence != existing.chunk_id
        ):
            continue
        result[key] = replace(
            existing,
            relation_type=new_type,
            confidence=min(
                99,
                CONFIDENCE["high"] + (_NUMBER_BONUS if existing.target_number else 0),
            ),
            chunk_id=evidence,
            excerpt=excerpt,
            occurrences=(
                *_occurrences([best], own_title, chunk_ids, texts),
                *existing.occurrences,
            )[:MAX_OCCURRENCES],
            method="llm",
        )

    merged = list(result.values())
    merged.sort(key=lambda item: -_RANK[item.relation_type])
    return merged[:MAX_RELATIONS]
