"""Negative-only comparisons for a single explicitly attributed assertion.

A matching string is never enough to grant a positive check. Decline comparisons
with alternatives, conditions, calculations, differing actors or ambiguous values.
"""

import re
import unicodedata
from fractions import Fraction

from app.agent.rate_bindings import card_rate_conflict
from app.agent.rate_bindings import rate_conflict as _rate_conflict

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
    name = _plain(label)
    limit = None
    if bound := re.search(
        r"的?(下限|最低(?:要求|标准|线|值)?|上限|最高(?:要求|标准|线|值)?)$", name
    ):
        limit = "min" if bound[1].startswith(("下", "最低")) else "max"
        name = name[: bound.start()]
    normalized = _plain(value)
    source = _ARTICLE.sub("", _plain(content))
    if card_rate_conflict(name, normalized, source, limit=limit):
        return True
    amount = re.fullmatch(
        r"(不得低于|不低于|至少|≥|>=|>|≤|<|<=|高于|低于|不高于|不得高于|不超过|不得超过)?(\d{1,30}(?:\.\d{1,30})?)%",
        normalized,
    )
    if not amount:
        return False
    name = name.removeprefix("总")
    floors = set()
    for metric, number in _RATE.findall(source):
        metric = metric.removeprefix("总")
        if name and name in {
            metric,
            metric.removesuffix("充足率"),
            metric.removesuffix("资本充足率"),
        }:
            floors.add(Fraction(number))
    return bool(floors) and (
        limit == "max"
        or floors != {Fraction(amount[2])}
        or amount[1] not in (None, "不得低于", "不低于", "至少", "≥", ">=")
    )


_SUPPLEMENT = re.compile(
    r"(?:^|[。;])([\u4e00-\u9fff]{2,18})在(?:满足|达到)(?:上述|前述)?最低"
    r"([\u4e00-\u9fff]{2,16})要求的基础上,(?:还|另)(?:应当|应|须|必须)(?:满足|达到)附加\2要求(?:[。;]|$)"
)
_ITEM = re.compile(r"\([一二三四五六七八九十\d]+\)")
_ANY = r"(?:(?:其中)?任(?:意|何)?一项|其中一项|其一)"
_ONE_ENOUGH = re.compile(
    rf"(?:只要|只需)?(?:{_ANY}(?:满足|符合)|(?:满足|符合){_ANY})(?:条件|要求)?(?:即可|即为|就|就算|即)(达标|合格)"
)
_ALL_REQUIRED = re.compile(
    r"(?:须|必须|应当)?同时(?:满足|符合)(?:才|才能|才算)(达标|合格)"
)
_PERIOD = re.compile(
    r"([\u4e00-\u9fff]{2,16}(?:应当|必须)自[\u4e00-\u9fff]{2,20}之日起)"
    r"(\d{1,5})(?:个)?(工作日|日|天)内([\u4e00-\u9fff]{2,18})"
)


def _condition_conflict(statement: str, source: str) -> tuple[str, str] | None:
    if "附加" in statement and (extra := _SUPPLEMENT.search(source)):
        actor, metric = extra.groups()
        if not re.search("免除|无需|不适用|除外", source) and re.fullmatch(
            rf"{actor}(?:(?:只要|只需)?(?:达到|满足)\d{{1,30}}(?:\.\d{{1,30}})?%(?:就|后|即),?)?"
            rf"(?:无需|不必)(?:再|另)?满足(?:任何)?附加(?:{metric})?要求",
            statement,
        ):
            return (
                "附加条件",
                f"所引条款另列{actor}的附加{metric}要求，不能据一般下限推断可免除。",
            )
    if not re.search("达标|合格|合规", statement):
        return None
    header, *items = _ITEM.split(source)
    if not 2 <= len(items) <= 9 or not header.endswith(":"):
        return None
    if "最低" in header and all("%" in item for item in items) and "合规" not in source:
        count = len(items)
        numeral = (
            str(count) + "零一二三四五六七八九"[count] + ("两" if count == 2 else "")
        )
        if re.fullmatch(
            rf"(?:上述)?[{numeral}]项(?:指标|条件|要求)"
            r"(?:全部|均|都)(?:满足|达标)(?:就|即)(?:代表|意味着|说明|表明)?(?:该行|该机构|该公司)?(?:全面|完全|整体)合规",
            statement,
        ):
            return (
                "适用范围",
                "所引条款只列出这些指标的最低要求，不足以认定机构全面合规。",
            )
    # Bind the verdict to the whole enumerated predicate, not the word 任意
    # alone: failing any one condition is the complement of satisfying all.
    parts = re.split("[,、]", statement)
    predicates = [re.split("[。;]", item)[0] for item in items]
    if parts[:-1] != predicates or re.search("不达标|不合格", header):
        return None
    if re.search(r"同时(?:符合|满足)(?:以下|下列)", header):
        if (one := _ONE_ENOUGH.fullmatch(parts[-1])) and one[1] in header:
            return (
                "条件关系",
                "原文要求同时满足所列条件，不能将任意一项满足作为充分条件。",
            )
    elif re.search(rf"(?:满足|符合)(?:以下|下列){_ANY}", header):
        if (all_of := _ALL_REQUIRED.fullmatch(parts[-1])) and all_of[1] in header:
            return "条件关系", "原文列出可选择的条件，不能据此要求全部同时满足。"
    return None


def _context_conflict(
    statement: str, source: str, document: str | None, version: str | None
) -> tuple[str, str] | None:
    if document and version and statement.count("《") == 1:
        edition = re.fullmatch(r"(\d{4})年(?:发布|修订|修正|版)", version)
        cited = re.match(
            rf"(?:据|根据|依据|按)?《{re.escape(_plain(document))}》\(?(\d{{4}})年(?:发布|修订|修正)?版",
            statement,
        )
        if edition and cited and edition[1] != cited[1]:
            return (
                "制度版本",
                f"所述版本年份与引用的{version}不符，请按同一版本核对条文。",
            )
    if "达到" in statement and re.search("门槛|标准|条件|应当|规定", statement):
        # A case observation ("实际已达到…") is not a regulatory threshold.
        # Require an explicit equality annotation and the same adjacent predicate.
        for anchor, value in re.findall(
            r"(?:^|[。;,:、)])([\u4e00-\u9fff]{2,24})(?<!不)(?<!未)(?<!不得)超过"
            r"(\d{1,20}(?:\.\d{1,20})?(?:天|日|份|票|万元|元|%))",
            source,
        ):
            inclusive = rf"{anchor}达到{re.escape(value)}\(含(?:本数|等于)?\)"
            if re.search(inclusive, statement) and not re.search(inclusive, source):
                return (
                    "门槛是否含本数",
                    "所引原文要求严格超过，不能把恰好达到门槛也算在内。",
                )
    if period := _PERIOD.fullmatch(statement):
        terms = {
            (m[2], m[3] == "工作日")
            for clause in re.split("[。;]", source)
            if (m := _PERIOD.fullmatch(clause))
            and (m[1], m[4]) == (period[1], period[4])
        }
        if len(terms) == 1 and (period[2], period[3] == "工作日") not in terms:
            return (
                "期限与单位",
                "所述期限与同一事项的原文不符，请核对天数以及是否按工作日计算。",
            )
    return None


def coverage_gap(question: str, answer: str, content: str) -> tuple[str, str] | None:
    """Check explicit subquestions against a sole cited source, never grant a pass."""
    query, body = _plain(question), _plain(answer)
    source = _ARTICLE.sub("", _plain(content))
    if extra := _SUPPLEMENT.search(source):
        actor, metric = extra.groups()
        if (
            actor in query
            and metric in query
            and metric in body
            and re.search("有何要求|哪些要求|全部要求|附加要求", query)
            and not re.search("仅|只问|不含|不考虑|不包括", query)
            and not re.search("另有|额外|附加|另行|另查|无法确定", body)
        ):
            return (
                "附加条件",
                f"答复未覆盖原文另列的{actor}附加{metric}要求，请一并核对。",
            )
    if amount := re.search(
        r"(罚款|罚金|违约金|赔偿金)(?:金额|数额|上限|下限)?(?:是|为)?(?:多少|几万元)",
        query,
    ):
        if (
            amount[1] not in body
            and not re.search(r"[0-9零一二三四五六七八九十百千万亿]元", body)
            and not re.search("不问|无需|不含|不考虑|不包括|忽略", query)
            and not re.search(
                r"(?:金额|数额).{0,8}(?:不详|未明|无法|不能)|(?:无法|不能|未列明).{0,8}(?:金额|数额)",
                body,
            )
        ):
            return "适用范围", f"答复未说明所问的{amount[1]}金额，不能从其他指标推算。"
    return None


def _bound_rule(text: str, source: str, document: str | None) -> str:
    """Drop only a lead naming this very source, never a different actor."""
    clause = text
    if document and "《" in text:
        clause = re.sub(
            rf"^(?:据|根据|依据|按)?《{re.escape(_plain(document))}》", "", clause
        )
    article = _ARTICLE.match(source)
    if article and clause.startswith(article[0]):
        clause = clause[len(article[0]) :]
    if clause != text:
        return re.sub(r"^(?:规定|要求)?[,:]?", "", clause)
    return clause


def explicit_conflict(
    claim: str,
    content: str,
    *,
    version: str | None = None,
    document: str | None = None,
) -> tuple[str, str] | None:
    raw = _plain(claim)
    statement = _ARTICLE.sub("", raw)
    if (
        not statement
        or len(statement) > 160
        or re.search(
            r'并非|不是|不能|不得据此|假如|若|错误|反例|以往|此前|原先|历史|旧版|例如|并不|假设|是否|试算|[?“”「」"]',
            statement,
        )
    ):
        return None
    if not re.search(r"%|元|不得|应当|必须|合规|达标|合格|附加|版|达到", statement):
        return None
    original = _plain(content)
    source = _ARTICLE.sub("", original)
    rule = _bound_rule(raw, original, document)
    if (
        issue := _rate_conflict(rule, source)
        or _condition_conflict(rule, source)
        or _context_conflict(statement, source, document, version)
    ):
        return issue
    if re.fullmatch(
        r"(?:本条规定|应当|应|处以?)?(?:罚款|罚金|违约金|赔偿金)(?:金额|数额)?(?:为|是|:)?(?:人民币)?\d{1,18}(?:\.\d{1,8})?(?:元|万元|亿元)",
        statement,
    ) and not re.search("罚|赔偿|违约|元", source):
        return (
            "适用范围",
            "所引条款未列明这项金额，不能从其他指标推算，请另核相应依据。",
        )
    if "无需" in statement or not re.search("元|不得|应当|必须", statement):
        return None
    clauses = [_ARTICLE.sub("", c) for c in re.split("[。;]", source) if c]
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
    if action := _ACT.fullmatch(statement.rsplit(",", 1)[-1]):
        actor, verb = action.groups()
        # Compare actor + action across an optional time window. An obligation
        # elsewhere (e.g. voting quorum after a meeting) is not the same action.
        stem = re.sub("^(?:按照|按|就)", "", verb)
        permitted = actor + "可以" + verb in clauses
        if not permitted and len(stem) >= 4:
            permission = re.search(
                rf"(?:^|[,;。]){actor}可以(?:在[^,;。]{{1,60}},)?(?:按照|按|就)?{stem}([\u4e00-\u9fff]{{0,18}})(?:$|[。;])",
                source,
            )
            # A shortened object must already be named before the permission.
            # e.g. 申请复核 and 申请复核材料延期 are not interchangeable.
            if permission:
                tail = permission[1]
                permitted = not tail or (
                    len(tail) >= 3 and tail in source[: permission.start()]
                )
        if permitted and not re.search(
            rf"(?:应当|必须|不得)[^。;]{{0,60}}{stem}", source
        ):
            return (
                "授权与强制义务",
                f"原文对“{verb}”使用“可以”，不能用另一项义务替代该许可。",
            )
    for clause in clauses:
        if exception := _EXCEPTION.fullmatch(clause):
            actor, verb, excluded = exception.groups()
            if re.fullmatch(
                rf"{actor}(?:(?:对|就){excluded}(?:一律|也|均)?|一律|均)不得{verb}",
                statement,
            ):
                return (
                    "禁止性规定的例外",
                    f"原文明确排除“{excluded}”，不能直接套用一般禁止性规定。",
                )
    return None
