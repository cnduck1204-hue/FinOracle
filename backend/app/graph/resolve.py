"""把被引用的制度解析到库内制度。

文号比标题可靠（标题常有简称与全称之分），所以文号唯一命中时优先采用；否则按规范化标题
匹配。任何一步命中多部制度都视为歧义，返回 None：图里宁可显示为“未收录”，也不乱连。

OCR 把个别字识别错时标题对不上，resolve_fuzzy 提供一个很窄的容错：长标题里恰好一个字不同。
"""

from collections import defaultdict
from collections.abc import Iterable
from uuid import UUID

from app.graph.normalize import canonical_key, extract_number, is_generic

# 容错只用于足够长的标题；短标题差一个字往往就是另一部制度
MIN_FUZZY_KEY_LENGTH = 12
# 数字或序数不同的标题是不同的制度（第四号、第六号；2012 年版、2023 年版），不能当作识别错误
_ORDINALS = frozenset("0123456789零〇一二三四五六七八九十百千")


def _differs_by_one_letter(first: str, second: str) -> bool:
    if len(first) != len(second):
        return False
    differing = [(a, b) for a, b in zip(first, second, strict=True) if a != b]
    return len(differing) == 1 and not (set(differing[0]) & _ORDINALS)


def _bigrams(key: str) -> set[str]:
    return {key[i : i + 2] for i in range(len(key) - 1)}


def similar_keys(
    key: str, candidates: Iterable[str], *, limit: int = 5, min_score: float = 0.5
) -> list[str]:
    """名称相近的候选键，按相邻两字的重合度（Jaccard）从高到低；供模型消歧时列出候选。"""
    mine = _bigrams(key)
    if not mine:
        return []
    scored = []
    for other in candidates:
        theirs = _bigrams(other)
        union = mine | theirs
        score = len(mine & theirs) / len(union) if union else 0.0
        if score >= min_score:
            scored.append((-score, other))
    return [other for _, other in sorted(scored)[:limit]]


class TitleIndex:
    def __init__(
        self, entries: Iterable[tuple[UUID, str, Iterable[str | None]]]
    ) -> None:
        """entries 为 (制度 ID, 登记标题, 各版本的文号)。"""
        self._by_key: dict[str, set[UUID]] = defaultdict(set)
        self._by_number: dict[str, set[UUID]] = defaultdict(set)
        self._keys_by_length: dict[int, list[str]] = defaultdict(list)
        for document_id, title, numbers in entries:
            key = canonical_key(title)
            if key and not is_generic(key):
                if key not in self._by_key:
                    self._keys_by_length[len(key)].append(key)
                self._by_key[key].add(document_id)
            for raw in numbers:
                if raw and (number := extract_number(raw)):
                    self._by_number[number].add(document_id)

    def resolve(self, title: str, number: str | None = None) -> UUID | None:
        """number 须是 extract_number 规范化后的文号。"""
        if number is not None:
            by_number = self._by_number.get(number, ())
            if len(by_number) == 1:
                return next(iter(by_number))
        by_title = self._by_key.get(canonical_key(title), ())
        if len(by_title) == 1:
            return next(iter(by_title))
        return None

    def resolve_fuzzy(self, title: str) -> UUID | None:
        """标题与库内某部制度只差一个字时解析到它；用于 resolve 失败之后。

        要求标题足够长、差异字不是数字或序数、且恰好唯一一部制度符合。库里已有同名制度
        （即使歧义）时不做容错，因为那说明引用并没有写错。
        """
        key = canonical_key(title)
        if len(key) < MIN_FUZZY_KEY_LENGTH or key in self._by_key:
            return None
        matches = {
            document_id
            for other in self._keys_by_length.get(len(key), ())
            if _differs_by_one_letter(key, other)
            for document_id in self._by_key[other]
        }
        return next(iter(matches)) if len(matches) == 1 else None
