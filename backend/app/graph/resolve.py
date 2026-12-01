"""把被引用的制度解析到库内制度。

文号比标题可靠（标题常有简称与全称之分），所以文号唯一命中时优先采用；否则按规范化标题
匹配。任何一步命中多部制度都视为歧义，返回 None：图里宁可显示为“未收录”，也不乱连。
"""

from collections import defaultdict
from collections.abc import Iterable
from uuid import UUID

from app.graph.normalize import canonical_key, extract_number, is_generic


class TitleIndex:
    def __init__(
        self, entries: Iterable[tuple[UUID, str, Iterable[str | None]]]
    ) -> None:
        """entries 为 (制度 ID, 登记标题, 各版本的文号)。"""
        self._by_key: dict[str, set[UUID]] = defaultdict(set)
        self._by_number: dict[str, set[UUID]] = defaultdict(set)
        for document_id, title, numbers in entries:
            key = canonical_key(title)
            if key and not is_generic(key):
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
