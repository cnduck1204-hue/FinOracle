"""Negative-only comparisons for a single explicitly attributed assertion.

A matching string is never enough to grant a positive check. Decline comparisons
with alternatives, conditions, calculations, differing actors or ambiguous values.
"""

import re
import unicodedata
from fractions import Fraction

_ARTICLE = re.compile(r"^第[一二三四五六七八九十百千〇零\d]+条")
_RATE = re.compile(
    r"(?<![级心])((?:核心一级|一级|总)?资本充足率|杠杆率|(?:综合|核心)偿付能力充足率)"
    r"(?:不得低于|不低于|最低(?:要求)?为|≥)(\d{1,30}(?:\.\d{1,30})?)%"
)
_AMOUNT = re.compile(
    r"([\u4e00-\u9fff]{0,12}(?:门槛|限额|起点|上限|下限))为(\d{1,30}(?:\.\d{1,30})?)(亿元|万元|元)"
)
_SCALE = {"元": 1, "万元": 10_000, "亿元": 100_000_000}
_ACT = re.compile(r"([\u4e00-\u9fff]{2,16})(?:必须|应当)([\u4e00-\u9fff]{2,24})")
_EXCEPTION = re.compile(
    r"([\u4e00-\u9fff]{2,14})不得([\u4e00-\u9fff]{2,20}),但([\u4e00-\u9fff]{2,16})除外"
)


def _plain(value: str) -> str:
    return "".join(
        unicodedata.normalize("NFKC", value).replace("**", "").split()
    ).strip("。;")


def card_floor_conflict(label: str, value: str, content: str) -> bool:
    """A stated minimum cannot borrow a neighbouring metric's percentage."""
    amount = re.fullmatch(
        r"(不得低于|不低于|至少|≥|>=|>|≤|<|<=|高于|低于)?(\d{1,30}(?:\.\d{1,30})?)%",
        _plain(value),
    )
    if not amount:
        return False
    name = _plain(label).removesuffix("最低要求").removesuffix("最低线")
    name = name.removeprefix("总")
    floors = set()
    for metric, number in _RATE.findall(_plain(content)):
        metric = metric.removeprefix("总")
        if name and name in {
            metric,
            metric.removesuffix("充足率"),
            metric.removesuffix("资本充足率"),
        }:
            floors.add(Fraction(number))
    return bool(floors) and (
        floors != {Fraction(amount[2])}
        or amount[1] in (">", "≤", "<", "<=", "高于", "低于")
    )


def explicit_conflict(claim: str, content: str) -> tuple[str, str] | None:
    statement = _ARTICLE.sub("", _plain(claim))
    if not statement or re.search(
        r"并非|不是|不能|不得据此|假如|若|错误|反例|以往|此前|原先|历史|旧版|例如|并不|无需",
        statement,
    ):
        return None
    if len(statement) > 100 or not (
        "%" in statement or "元" in statement or re.search("不得|应当|必须", statement)
    ):
        return None
    clauses = [_ARTICLE.sub("", c) for c in re.split("[。;]", _plain(content)) if c]
    if rate := _RATE.fullmatch(statement):
        metric, claimed = rate.groups()
        values = set()
        for clause in clauses:
            # A qualifier in another part of this sentence can change the rate.
            parts = [
                _RATE.fullmatch(re.sub(r"^\([一二三四五六七八九十\d]+\)", "", part))
                for part in clause.split(",")
            ]
            if all(parts):
                values.update(Fraction(m[2]) for m in parts if m and m[1] == metric)
        if len(values) == 1 and Fraction(claimed) not in values:
            return (
                metric + "最低线",
                f"所列{claimed}%与原文中该指标的最低线不符，不能用同条其他指标的数值替代。",
            )
    if amount := _AMOUNT.fullmatch(statement):
        name, value, unit = amount.groups()
        amounts = {
            Fraction(m[2]) * _SCALE[m[3]]
            for c in clauses
            if (m := _AMOUNT.fullmatch(c)) and m[1] == name
        }
        if len(amounts) == 1 and Fraction(value) * _SCALE[unit] not in amounts:
            return (
                name + "金额",
                f"列示的{value}{unit}与所引条款按同一单位换算后的金额不符。",
            )
    if action := _ACT.fullmatch(statement):
        actor, verb = action.groups()
        if actor + "可以" + verb in clauses and not any(
            verb in c and re.search("应当|必须|不得", c) for c in clauses
        ):
            return (
                "授权与强制义务",
                f"原文对“{verb}”使用“可以”，不能用另一项义务替代该许可。",
            )
    for clause in clauses:
        if exception := _EXCEPTION.fullmatch(clause):
            actor, verb, excluded = exception.groups()
            if re.fullmatch(
                rf"{actor}(?:对|就){excluded}(?:一律|也|均)?不得{verb}", statement
            ):
                return (
                    "禁止性规定的例外",
                    f"原文明确排除“{excluded}”，不能直接套用一般禁止性规定。",
                )
    return None
