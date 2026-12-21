"""Literal percentage bounds. No inference of an institution's compliance.

Both sides must be explicit rules for the same metric. Numeric equality alone,
or finding all percentages somewhere in the article, proves nothing.
"""

import re
from collections import defaultdict
from decimal import Decimal

# Match whole labels, not suffixes: 一级资本充足率 also occurs inside 核心一级资本充足率.
_NAME = re.compile(r"[\u4e00-\u9fff]{1,30}(?:率|比例|占比|比重)")
_PERCENT = re.compile(r"(\d{1,30}(?:\.\d{1,30})?)%")
_OPERATORS = {
    "≥": ("不得低于", "不低于", "不少于", "至少", "≥", ">="),
    "≤": ("不得高于", "不高于", "不得超过", "不超过", "至多", "≤", "<="),
    ">": ("高于", "超过", "大于", ">"),
    "<": ("低于", "少于", "小于", "<"),
}
_SIGNS = {alias: sign for sign, aliases in _OPERATORS.items() for alias in aliases}
_CARD_VALUE = re.compile(rf"({'|'.join(_SIGNS)})?{_PERCENT.pattern}")
_QUALIFIED = re.compile(
    r"若|另有规定|除外|不适用|第[一二三四五六七八九十\d]+档|适当调整"
)
_LABEL = re.compile(r"的?(最低|最高)(?:值|要求|标准|限额|门槛)?(?:分别)?(?:为|是|:)$")
_BOUND = re.compile(
    rf"({_NAME.pattern})的?(必须|须|应当)?({'|'.join(_SIGNS)}){_PERCENT.pattern}"
)
_LIST_TITLE = re.compile(r"(最低|最高)(?:要求|标准|值)(?:为|是|如下)?:")
_LIST_ITEM = re.compile(rf"({_NAME.pattern}):?{_PERCENT.pattern}")
_ITEM = re.compile(r"^\([一二三四五六七八九十\d]+\)")
Boundary = tuple[str, Decimal]


def _name(label: str) -> str:
    return "资本充足率" if label == "总资本充足率" else label


def _parse(text: str) -> list[tuple[str, Boundary]]:
    """Accept complete parallel lists only. Never zip different lengths."""
    if title := _LIST_TITLE.match(text):
        sign = "≥" if title[1] == "最低" else "≤"
        named = [
            _LIST_ITEM.fullmatch(p) for p in re.split(r"[,、;]", text[title.end() :])
        ]
        if len(named) <= 8 and all(named):
            return [(_name(m[1]), (sign, Decimal(m[2]))) for m in named if m]
        text = text[title.end() :]
    parts = re.split(r"[,、;]", text)
    matches = [_BOUND.fullmatch(_ITEM.sub("", part)) for part in parts]
    if all(matches):
        # A bare “高于/低于” can describe actual performance rather than a
        # requirement. Do not turn a trial observation into a statutory limit.
        if any(
            m and not m[2] and m[3] in {"高于", "低于", "超过", "大于", "小于", "少于"}
            for m in matches
        ):
            return []
        return [(_name(m[1]), (_SIGNS[m[3]], Decimal(m[4]))) for m in matches if m]

    # e.g. 甲占比和乙占比的最低要求分别为7%和8%. Only split 和 in a parallel list.
    digits = re.search(r"\d", text)
    if not digits or not (label := _LABEL.search(text[: digits.start()])):
        return []
    split = r"[,、和及与]" if "分别" in label[0] else r"[,、]"
    names = re.split(split, text[: label.start()])
    values = re.split(split, text[digits.start() :])
    if (
        len(names) != len(values)
        or len(names) > 8
        or (len(names) > 1 and "分别" not in label[0])
        or not all(_NAME.fullmatch(n) for n in names)
        or not all(_PERCENT.fullmatch(v) for v in values)
    ):
        return []
    sign = "≥" if label[1] == "最低" else "≤"
    return [
        (_name(n), (sign, Decimal(v[:-1]))) for n, v in zip(names, values, strict=True)
    ]


def _source_bounds(source: str) -> dict[str, set[Boundary]]:
    rules: dict[str, set[Boundary]] = defaultdict(set)
    if _QUALIFIED.search(source):
        return rules
    for clause in re.split("[。;]", source):
        # An enumerated first item often follows an introductory colon.
        header, sep, tail = clause.partition(":")
        if (
            sep
            and _ITEM.match(tail)
            and re.search("最低|最高|同时符合|同时满足", header)
        ):
            clause = tail
        for name, bound in _parse(clause):
            rules[name].add(bound)
    return rules


def card_rate_conflict(
    name: str, value: str, source: str, *, limit: str | None
) -> bool:
    """A bare percentage in a bound column inherits its label's direction."""
    amount = _CARD_VALUE.fullmatch(value)
    if not amount or not _NAME.fullmatch(name):
        return False
    values = _source_bounds(source).get(_name(name))
    if not values:
        return False
    sign = _SIGNS.get(amount[1])
    if len(values) != 1:
        # Suppress an ambiguous projection; never choose one of several tiers.
        return True
    (op, number) = next(iter(values))
    return (
        number != Decimal(amount[2])
        or (sign is not None and sign != op)
        or (limit == "min" and op not in ("≥", ">"))
        or (limit == "max" and op not in ("≤", "<"))
    )


def rate_conflict(claim: str, source: str) -> tuple[str, str] | None:
    if "%" not in claim or "%" not in source:
        return None
    claimed = _parse(claim)
    if not claimed:
        return None
    rules = _source_bounds(source)
    for metric, bound in claimed:
        values = rules.get(metric, set())
        if len(values) != 1 or bound in values:
            continue
        sign, value = next(iter(values))
        label = "最低线" if sign in ("≥", ">") else "上限"
        return (
            metric + label,
            f"所列数值或比较方向与原文中“{metric}”的要求（{sign}{value}%）不符，请核对指标和是否包含本数。",
        )
    return None
