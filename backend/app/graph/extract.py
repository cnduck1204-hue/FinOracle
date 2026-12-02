"""从制度条文中抽取与其他制度的关系（规则法）。

输入是版本的切片文本，输出是每个被提及制度的一条关系。同一制度被多次提及时合并为一条，
关系类型取最强的一种（废止 > 修订 > 依据 > 引用），并保留最强一次提及的出处作为证据。

规则按真实监管文件的写法设计，宁可漏连也不乱连：

- 废止：``《X》（文号）同时废止``、``废止《X》``，以及多部并列的 ``《A》（号）、《B》（号）同时废止``。
- 修订：``对《X》进行了修订``、``在《X》第N条增加……``。
- 依据：``根据《X》……制定``。
- 引用：其余的书名号引用。
- 批量废止通知：“关于部分规范性文件废止和宣布失效的通知”的附件按“序号、标题、文号”逐件列出，
  逐件识别为废止，以文号解析。
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from app.graph.normalize import (
    canonical_key,
    extract_number,
    is_generic,
    looks_like_regulation,
)
from app.rag.parsing.text_utils import CHINESE_NUMERAL, compact

REPEALS = "repeals"
AMENDS = "amends"
BASED_ON = "based_on"
CITES = "cites"

_RANK = {REPEALS: 4, AMENDS: 3, BASED_ON: 2, CITES: 1}
_BASE_CONFIDENCE = {REPEALS: 90, AMENDS: 85, BASED_ON: 85, CITES: 60}
# 单个版本保留的关系上限，防止异常文本（如目录、清单）产生海量边
MAX_RELATIONS = 200
# 每条关系保留的提及明细上限；总次数另记在 mentions
MAX_OCCURRENCES = 20
_EXCERPT_BEFORE = 40
_EXCERPT_AFTER = 70

_TITLE = re.compile(r"《([^《》]{2,100})》")
_PAREN = r"[（(][^（）()]*[）)]"
_NUMBER_PAREN = re.compile(r"^[（(]([^（）()]{2,60})[）)]")
_ARTICLE = re.compile(
    rf"^第{CHINESE_NUMERAL}条(?:第{CHINESE_NUMERAL}款)?(?:第{CHINESE_NUMERAL}项)?"
)
_REPEAL_TAIL = re.compile(
    rf"^(?:(?:、|和|及|与)《[^《》]+》(?:{_PAREN})?)*"
    # “自本通知印发之日起废止”“自本办法施行之日起同时废止”
    r"(?:自[^，。；《》（）]{1,20}之日起)?"
    r"(?:同时|一并|予以|均)?(?:废止|失效|停止执行|不再执行)"
)
_REPEAL_BEFORE = re.compile(r"(?:废止|停止执行|宣布失效)$")
_AMEND_TAIL = re.compile(r"^(?:进行了?|作了?|予以)(?:修订|修改|修正)")
_AMEND_ARTICLE_TAIL = re.compile(r"^(?:作如下)?(?:增加|修改|删除|调整|修订|修正|替换)")
_BASIS_BEFORE = re.compile(
    rf"(根据|依据|按照|遵照|参照|依照)(?:《[^《》]+》(?:{_PAREN})?(?:、|和|及|与|以及)?)*$"
)
_ENACT = re.compile(r"制定|制订|编制|修订|印发|发布")
_URL = re.compile(r"^(?:https?:|www\.)", re.IGNORECASE)
# 《X》（文号，以下简称《Y》）：后文的《Y》指的就是 X
_ANY_PAREN = re.compile(r"^[（(][^（）()]*[）)]")
_ALIAS = re.compile(r"简称《([^《》]{2,60})》")
# 批量废止通知附件里一件文件的文号行，如“银监发〔2009〕37号”，个别带多出的右括号
_LIST_NUMBER = re.compile(r"^[（(]?[一-鿿]{1,14}[〔\[（(]\d{4}[〕\]）)]\d+号[）)]?$")
_LIST_INDEX = re.compile(r"^\d{1,3}$")
_MIN_LISTED_TITLE = 6


@dataclass(frozen=True, slots=True)
class ChunkText:
    """参与抽取的切片；chunk_id 用于把证据指回原文。"""

    chunk_id: int | None
    text: str


@dataclass(frozen=True, slots=True)
class Occurrence:
    """关系在条文中的一次提及。"""

    chunk_id: int | None
    # 这一处提及自身的类型，可能比关系整体的类型弱
    relation_type: str
    # 这一处引用了对方的哪一条
    article: str | None
    excerpt: str


@dataclass(frozen=True, slots=True)
class ExtractedRelation:
    relation_type: str
    target_title: str
    # canonical_key(target_title)，同一制度的不同写法共用一个键
    target_key: str
    # 规范化后的文号（见 normalize.extract_number），未写文号时为 None
    target_number: str | None
    article: str | None
    chunk_id: int | None
    excerpt: str
    mentions: int
    confidence: int
    # 名称像一部制度；不像的引用只在能解析到库内制度时才保留
    regulation_like: bool
    # 全部提及，按条文顺序，至多 MAX_OCCURRENCES 处；mentions 是不设上限的总次数
    occurrences: tuple[Occurrence, ...] = ()
    # rule 为规则识别；llm 为模型通读条文补出或改正的（见 llm_extract）
    method: str = "rule"


@dataclass(slots=True)
class _Mention:
    relation_type: str
    title: str
    key: str
    number: str | None
    article: str | None
    chunk_id: int | None
    excerpt: str
    count: int = 1


def _classify(text: str, start: int, end: int, tail: str, article: str | None) -> str:
    before = text[max(0, start - 120) : start]
    if article is None and (_REPEAL_TAIL.match(tail) or _REPEAL_BEFORE.search(before)):
        return REPEALS
    if before.endswith("对") and article is None and _AMEND_TAIL.match(tail):
        return AMENDS
    if before.endswith(("在", "将", "对")) and _AMEND_ARTICLE_TAIL.match(tail):
        return AMENDS
    basis = _BASIS_BEFORE.search(before)
    if basis and basis[1] in ("根据", "依据") and article is None:
        sentence = text[end : end + 100].split("。")[0]
        if _ENACT.search(sentence):
            return BASED_ON
    return CITES


@dataclass(frozen=True, slots=True)
class _Alias:
    title: str
    key: str
    number: str | None


def _aliases(chunks: Sequence[ChunkText]) -> dict[str, _Alias]:
    """各简称对应的全称，键为简称的 canonical_key。"""
    found: dict[str, _Alias] = {}
    for chunk in chunks:
        text = compact(chunk.text)
        for match in _TITLE.finditer(text):
            paren = _ANY_PAREN.match(text[match.end() :])
            if paren is None or (alias := _ALIAS.search(paren[0])) is None:
                continue
            title = match[1].strip()
            found.setdefault(
                canonical_key(alias[1]),
                _Alias(title, canonical_key(title), extract_number(paren[0])),
            )
    return found


def quotes_other_regulations(title: str) -> bool:
    """“关于修改部分规章的决定”的正文附有被修改规章的全文，里面的“同时废止”不是本决定的废止。"""
    return title.endswith("决定") and ("修改" in title or "修订" in title)


def _mentions(
    chunk: ChunkText,
    own_keys: frozenset[str],
    own_numbers: frozenset[str],
    aliases: dict[str, _Alias],
    *,
    demote_repeals: bool,
) -> list[_Mention]:
    text = compact(chunk.text)
    found: list[_Mention] = []
    for match in _TITLE.finditer(text):
        title = match[1].strip()
        # 网页底部的“国家金融监督管理总局发布《X》https://…”是页面链接，不是条文引用
        if _URL.match(text[match.end() : match.end() + 8]):
            continue
        key = canonical_key(title)
        alias = aliases.get(key)
        if alias is not None:
            # 《办法》《公司治理准则》这类简称按全称计，即使简称本身是通称
            title, key = alias.title, alias.key
        elif not key or is_generic(key):
            continue
        if key in own_keys:
            continue

        tail = text[match.end() :]
        number = alias.number if alias is not None else None
        if paren := _NUMBER_PAREN.match(tail):
            written = extract_number(paren[1])
            if written is not None:
                number = written
                tail = tail[paren.end() :]
        if number is not None and number in own_numbers:
            continue
        article = None
        if cited := _ARTICLE.match(tail):
            article = cited[0]
            tail = tail[cited.end() :]

        relation_type = _classify(text, match.start(), match.end(), tail, article)
        if demote_repeals and relation_type == REPEALS:
            relation_type = CITES
        start = max(0, match.start() - _EXCERPT_BEFORE)
        found.append(
            _Mention(
                relation_type=relation_type,
                title=title,
                key=key,
                number=number,
                article=article,
                chunk_id=chunk.chunk_id,
                excerpt=text[start : match.end() + _EXCERPT_AFTER],
            )
        )
    return found


def is_repeal_notice(title: str) -> bool:
    """“关于部分规范性文件废止和宣布失效的通知”一类，正文是被废止文件的清单。"""
    return bool(re.search("废止|失效", title)) and title.strip().endswith(
        ("通知", "公告", "决定")
    )


def _listed_documents(text: str) -> list[tuple[str, str | None]]:
    """清单里逐件列出的 (标题, 规范化文号)。

    附件按“序号、标题（可能折成几行）、文号”排版，序号和文号各占一行，所以按行解析；
    清单以外的段落没有单独成行的文号，不会被误判。
    """
    items: list[tuple[str, str | None]] = []
    title: list[str] = []
    for line in (line.strip() for line in text.splitlines()):
        if not line:
            continue
        if _LIST_INDEX.match(line):
            title = []
        elif title and _LIST_NUMBER.match(line):
            items.append(("".join(title), extract_number(line)))
            title = []
        else:
            title.append(compact(line))
    return [(name, number) for name, number in items if len(name) >= _MIN_LISTED_TITLE]


def _repeal_list_relations(
    chunks: Sequence[ChunkText], own_keys: frozenset[str]
) -> list[ExtractedRelation]:
    found: dict[str, ExtractedRelation] = {}
    for chunk in chunks:
        for title, number in _listed_documents(chunk.text):
            key = canonical_key(title)
            if not key or key in own_keys or key in found:
                continue
            excerpt = f"{title}（{number}）" if number else title
            found[key] = ExtractedRelation(
                relation_type=REPEALS,
                target_title=title,
                target_key=key,
                target_number=number,
                article=None,
                chunk_id=chunk.chunk_id,
                excerpt=excerpt[:200],
                mentions=1,
                confidence=95 if number else 90,
                regulation_like=True,
                occurrences=(Occurrence(chunk.chunk_id, REPEALS, None, excerpt[:200]),),
            )
    return list(found.values())[:MAX_RELATIONS]


def extract_relations(
    chunks: Sequence[ChunkText],
    *,
    own_title: str,
    own_numbers: Sequence[str] = (),
) -> list[ExtractedRelation]:
    """按条文顺序抽取关系；跳过对本制度自身的提及。

    own_numbers 是本制度各版本登记的文号（已规范化），文号相同的引用也视为自引。
    """
    own_keys = frozenset({canonical_key(own_title)})
    if is_repeal_notice(own_title) and (
        listed := _repeal_list_relations(chunks, own_keys)
    ):
        return listed
    numbers = frozenset(own_numbers)
    aliases = _aliases(chunks)
    demote_repeals = quotes_other_regulations(own_title)
    merged: dict[str, _Mention] = {}
    occurrences: dict[str, list[Occurrence]] = {}
    for chunk in chunks:
        for mention in _mentions(
            chunk, own_keys, numbers, aliases, demote_repeals=demote_repeals
        ):
            occurrences.setdefault(mention.key, []).append(
                Occurrence(
                    mention.chunk_id,
                    mention.relation_type,
                    mention.article,
                    mention.excerpt,
                )
            )
            current = merged.get(mention.key)
            if current is None:
                merged[mention.key] = mention
                continue
            count = current.count + 1
            number = current.number or mention.number
            if _RANK[mention.relation_type] > _RANK[current.relation_type]:
                mention.count = count
                mention.number = number
                merged[mention.key] = mention
            else:
                current.count = count
                current.number = number

    relations = [
        ExtractedRelation(
            relation_type=item.relation_type,
            target_title=item.title,
            target_key=item.key,
            target_number=item.number,
            article=item.article,
            chunk_id=item.chunk_id,
            excerpt=item.excerpt,
            mentions=item.count,
            confidence=min(
                99,
                _BASE_CONFIDENCE[item.relation_type]
                + (5 if item.number else 0)
                + (5 if item.article and item.relation_type == CITES else 0),
            ),
            regulation_like=looks_like_regulation(item.key, item.number),
            occurrences=tuple(occurrences[item.key][:MAX_OCCURRENCES]),
        )
        for item in merged.values()
    ]
    # dict 保持首次出现的顺序；稳定排序后同强度的关系仍按条文顺序排列
    relations.sort(key=lambda item: -_RANK[item.relation_type])
    return relations[:MAX_RELATIONS]
