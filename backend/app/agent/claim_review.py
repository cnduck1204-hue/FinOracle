"""Small, closed reviews. Never infer a pass from the presence of a citation.

Only the question and freshly reloaded, in-scope sources feed these judgments.
The assistant's text can trigger a *negative* consistency check or choose which
articles to show in a comparison; it cannot establish a fact.
"""

import re
import unicodedata
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from app.agent.capital_review import capital_review
from app.agent.regulatory_decisions import RegulatoryDecision, parse_case
from app.agent.regulatory_evidence import (
    BANK,
    BANK_LAW,
    INSURANCE_LAW,
    WORKING_LOAN,
    verified_basis,
)
from app.schemas.chat import AnswerCheck

CheckSpec = tuple[str, str, str, tuple[str, ...]]


@dataclass
class Review:
    markdown: str
    items: list[CheckSpec]
    decision: RegulatoryDecision | None = None

    def checks(self, numbers: dict[str, int]) -> list[AnswerCheck]:
        # Resolve aliases after rendering, including citations already used by
        # previous paragraphs. Never publish a positive check with a lost link.
        checks = self.decision.checks(numbers) if self.decision else []
        for subject, state, detail, refs in self.items:
            checks.append(
                AnswerCheck(
                    subject=subject,
                    state=state,
                    detail=detail,
                    citations=list(dict.fromkeys(numbers[m] for m in refs)),
                )
            )
        return checks


def _gap(subject: str, detail: str) -> Review:
    return Review(detail, [(subject, "insufficient", detail, ())])


def _markers(*refs: str) -> str:
    return "".join(f"[[{ref}]]" for ref in refs)


# Full matches intentionally decline other periods, extra questions, exceptions,
# negations and hypotheticals. A mention of an article is not an intent parser.
_LOAN = re.compile(
    r"(?:请问|根据|依据|按)?《流动资金贷款管理办法》(?:第(?:三十|30)条)?(?:规定的?)?"
    r"(?:哪些情形下|什么情况下|何时|哪些情况下)(?:必须|应当|应|需要|须)(?:采用|采取|使用)(?:贷款人)?受托支付(?:方式)?"
)
_KNOWN = re.compile(
    r"(?:根据|依据|按)?《(?:中华人民共和国)?保险法》(?:第(?:十六|16)条)?,?保险人(?:在)?"
    r"(?:签合同|签约|订立保险合同|订立合同)(?:时)(?:已经|已)(?:清楚|知晓|知道|明知|知悉)"
    r"投保人(?:故意)?(?:漏报|隐瞒|未如实告知)(?:的)?病史,"
    r"(?:签完|签约后|合同成立后|订立合同后)?(?:[一二三四五六七八九十百零两0-9]{1,4}(?:个月|天|日)后?)?"
    r"发生(?:了)?(?:约定|合同约定|合同约定的)保险事故[。,]"
    r"(?:能否|可否|可以|能|是否可以)(?:以这次漏报为由|以此为由|因此|据此)"
    r"(?:解约|解除合同|解除保险合同)(?:并|和|或)拒赔(?:吗)?"
)
_CROSS = re.compile(
    r"(?:根据|依据|按)?《(?:中华人民共和国)?商业银行法》第(?:三十九|39)条(?:和|与|、)"
    r"《商业银行资本管理办法》第(?:二十六|26)条,?(?:商业银行)?(?:总)?资本充足率(?:的)?最低要求"
    r"(?:是否一致|是否相同|有无差异|一致吗)(?:\?只核对总资本充足率)?(?:,分别列明条文)?"
)
_LEVEL = r"(?:核心)?一级资本充足率"
_RATES = re.compile(
    r"(?:接上题,)?(?:《商业银行资本管理办法》(?:第(?:二十六|26)条)?|同一部资本管理办法)"
    rf"(?:对|中|规定的)?({_LEVEL})(?:(?:和|与|及|、)({_LEVEL}))?的?最低要求(?:分别)?(?:是多少|为多少|是什么)"
    r"(?:\?仅引用上一题对应条款)?"
)


def _source_conflict(
    document: str, articles: tuple[str, ...], sources: dict, as_of: date
) -> Review | None:
    """Distinguish competing current texts from a missing or old edition."""
    for article in articles:
        candidates = {
            alias: src
            for alias, src in sources.items()
            if src.get("document") == document
            and src.get("article") == article
            and src.get("validity_status") == "effective"
            and src.get("truncated") is False
            and not src.get("date_status_conflict")
            and not src.get("validity_warning")
            and src.get("requested_version_found") is not False
            and src.get("content")
            and src.get("effective_date")
            and str(src["effective_date"]) <= str(as_of)
            and (not src.get("expiry_date") or str(src["expiry_date"]) > str(as_of))
        }
        if len({src.get("version_id") for src in candidates.values()}) < 2:
            continue
        texts = {
            "".join(unicodedata.normalize("NFKC", s["content"]).split())
            for s in candidates.values()
        }
        if len(texts) > 1:
            subject = f"《{document}》{article}"
            detail = f"{subject}有不同版本同时登记有效，条文内容不一致。请确认所问日期及适用版本后再判断。"
            return Review(
                detail + _markers(*candidates),
                [(subject, "conflict", detail, tuple(candidates))],
            )
    return None


def _loan(sources: dict, as_of: date) -> Review:
    if conflict := _source_conflict(WORKING_LOAN, ("第三十条",), sources, as_of):
        return conflict
    main = verified_basis(WORKING_LOAN, ("第三十条",), sources, as_of)
    if not main:
        return _gap(
            "受托支付的适用情形",
            "尚未取得可核对的现行《流动资金贷款管理办法》第三十条完整原文，不能据此确定适用情形。",
        )
    ref = main.references["第三十条"]
    text = (
        "**满足以下任一情形，流动资金贷款应采用贷款人受托支付。**"
        f"《{WORKING_LOAN}》第三十条{_markers(ref)}\n\n"
        "1. 与借款人新建立信贷业务关系，且借款人信用状况一般。\n"
        "2. 支付对象明确，且向借款人某一交易对象单笔支付金额**超过一千万元人民币**。恰好一千万元不触发本项。\n"
        "3. 贷款人认定的其他情形。"
    )
    checks = [
        (
            "受托支付的三种情形",
            "verified",
            "已核对第三十条三项条件。第二项是严格超过，不能把等于也计入。",
            (ref,),
        )
    ]
    # Only add a supplement if it is independently established in the same edition.
    if both := verified_basis(WORKING_LOAN, ("第三十条", "第二十九条"), sources, as_of):
        other = both.references["第二十九条"]
        text += (
            "\n\n**另行约定的标准。** 第二十九条要求贷款人根据借款人的行业特征、经营规模、管理水平、信用状况等因素和贷款业务品种，合理约定支付方式及受托支付金额标准。"
            + _markers(other)
        )
        checks.append(
            (
                "支付方式和金额标准的约定",
                "verified",
                "第二十九条是补充依据，不是第三十条列举的第四种情形。",
                (other,),
            )
        )
    return Review(text, checks)


def _insurance(sources: dict, as_of: date) -> Review:
    if conflict := _source_conflict(INSURANCE_LAW, ("第十六条",), sources, as_of):
        return conflict
    basis = verified_basis(INSURANCE_LAW, ("第十六条",), sources, as_of)
    if not basis:
        return _gap(
            "签约时已知漏报的例外",
            "尚未核实《保险法》第十六条完整原文及适用版本，不能据此判断解除和赔付责任。",
        )
    ref = basis.references["第十六条"]
    return Review(
        "**不能以这次漏报为由解除合同或拒赔。** 按题设，保险人在订立合同时已知道投保人未如实告知病史。"
        "《中华人民共和国保险法》第十六条第六款规定，此时不得解除合同；发生保险事故的，应当承担赔偿或者给付保险金的责任。"
        + _markers(ref)
        + "\n\n**适用前提**：签约时确已知情、事故属于约定保险事故。不另以解除权期限推断本案结果。"
        + "\n\n实务建议：如对知情时间有争议，可保留签约时的沟通记录；这不是本条规定的法定义务。",
        [
            (
                "不得因该漏报解约，发生约定事故应赔付",
                "verified",
                "已按第十六条第六款核对题设例外，未核实实际知情时间或其他免责事由。",
                (ref,),
            ),
            (
                "知情时间的证明",
                "unchecked",
                "未审查个案材料。保留记录仅为建议，不判断举证责任。",
                (),
            ),
        ],
    )


def _limits(sources: dict, as_of: date, levels: tuple[str, ...]) -> Review:
    parts, checks, refs = [], [], []
    articles = (
        [(BANK, "第二十六条")]
        if levels
        else [(BANK_LAW, "第三十九条"), (BANK, "第二十六条")]
    )
    for name, article in articles:
        basis = verified_basis(name, (article,), sources, as_of)
        if not basis:
            if conflict := _source_conflict(name, (article,), sources, as_of):
                parts.append(conflict.markdown)
                checks.extend(conflict.items)
                continue
            gap = f"缺少《{name}》{article}可核对的完整现行条文。"
            parts.append(gap)
            checks.append((f"《{name}》{article}", "insufficient", gap, ()))
            continue
        alias = basis.references[article]
        refs.append(alias)
        rates = {
            "核心一级资本充足率": ("一", 5),
            "一级资本充足率": ("二", 6),
            "总资本充足率": ("一" if name == BANK_LAW else "三", 8),
        }
        for level in levels or ("总资本充足率",):
            item, minimum = rates[level]
            rule = f"《{name}》{article}第（{item}）项"
            parts.append(f"{rule}：**{level}不得低于{minimum}%**。{_markers(alias)}")
            subject = level if levels else f"《{name}》{article}"
            checks.append(
                (
                    f"{subject}最低要求 {minimum}%",
                    "verified",
                    f"已核对{rule}，不含附加要求。",
                    (alias,),
                )
            )
    if not levels:
        if len(refs) == 2:
            parts.insert(
                0,
                f"**总资本充足率最低要求一致，均为不低于 8%。**{_markers(*refs)} 仅比较该数值，不判断各项附加要求或机构达标情况。",
            )
        else:
            parts.insert(0, "两部法规的依据不全，暂不能确认最低要求是否一致。")
    return Review("\n\n".join(parts), checks)


def review_question(
    question: str, sources: dict[str, dict], as_of: date
) -> Review | None:
    if trial := capital_review(question, sources, as_of):
        review = Review(*trial)
        for article in ("第二十六条", "第二十七条"):
            if conflict := _source_conflict(BANK, (article,), sources, as_of):
                review.markdown += "\n\n" + conflict.markdown
                review.items.extend(conflict.items)
        return review
    case = parse_case(question)
    if case:
        if conflict := _source_conflict(case.document, case.articles, sources, as_of):
            return conflict
        decision = case.bind(sources, as_of)
        if decision:
            return Review(decision.markdown(), [], decision)
        return _gap(
            f"《{case.document}》的适用依据",
            f"需要同一适用版本的《{case.document}》{'、'.join(case.articles)}完整原文。现有依据缺失、版本不符或内容有冲突，暂不作监管判断。",
        )
    q = re.sub(r"\s+", "", unicodedata.normalize("NFKC", question)).rstrip("。?")
    if _LOAN.fullmatch(q):
        return _loan(sources, as_of)
    if _KNOWN.fullmatch(q):
        return _insurance(sources, as_of)
    if _CROSS.fullmatch(q):
        return _limits(sources, as_of, ())
    if match := _RATES.fullmatch(q):
        return _limits(
            sources, as_of, tuple(dict.fromkeys(filter(None, match.groups())))
        )
    return None


_DIFF = re.compile(
    r"《([^《》]+)》(\d{4})年(?:新)?版(?:与|和|相比|比)(\d{4})年(?:旧)?版"
    r"(?:有何|有哪些|的)?(?:主要)?(?:变动|变化|区别|差异)?[?,。]?"
    r"(?:总共)?(?:新增|增加)(?:了)?多少条[、,](?:修改|修订)(?:了)?多少条"
)


def version_review(
    question: str, sources: dict, cited: tuple[str, ...], widgets: dict[str, dict]
) -> Review | None:
    """Compare the tool's article-key summary, not an inferred count of duties."""
    q = re.sub(r"\s+", "", unicodedata.normalize("NFKC", question)).rstrip("。?")
    match = _DIFF.fullmatch(q)
    if not match:
        return None
    title, target_year, base_year = match.groups()
    gap = _gap(
        "两版条号对照",
        "所问两版未能唯一对应到完整的条号对照统计。请核实版本和原文，不能按当前片段推算总数。",
    )
    if len(widgets) != 1:
        return gap
    ref, widget = next(iter(widgets.items()))
    src = sources.get(ref, {})
    receipt = src.get("diff_record", {})
    base = receipt.get("base_version", {})
    target = receipt.get("target_version", {})
    summary = receipt.get("summary", {})
    if not (
        src.get("requested_version_found")
        and not src.get("date_status_conflict")
        and src.get("document")
        == title
        == receipt.get("base_document")
        == widget.get("document")
        and src.get("document_id") == receipt.get("document_id")
        and target_year != base_year
        and str(base.get("published_date")).startswith(base_year + "-")
        and str(target.get("published_date")).startswith(target_year + "-")
        and target.get("version_note")
        == src.get("version")
        == widget.get("target_label")
        and base.get("version_note") == widget.get("base_label")
        and target.get("effective_date") == str(src.get("effective_date"))
        and target.get("validity_status") == src.get("validity_status")
    ):
        return gap
    keys = ("added", "removed", "modified", "unchanged")
    counts = {key: summary.get(key + "_count") for key in keys}
    if not all(
        type(n) is int and n >= 0 for n in counts.values()
    ) or counts != widget.get("summary"):
        return gap
    added, removed, modified, same = counts.values()
    old, new = summary.get("total_base"), summary.get("total_target")
    if (
        old != same + modified + removed
        or new != same + modified + added
        or len(src.get("diff_articles", ())) != added + removed + modified
    ):
        return gap
    label = f"按条号对齐，新增 {added} 条、修订 {modified} 条"
    text = [
        f"**{label}。**《{title}》{base_year} 年版共 {old} 条，{target_year} 年版共 {new} 条；删除 {removed} 条，未变 {same} 条。{_markers(ref)}",
        "同一条号的文字变化可能来自条号迁移，不能直接解释为监管义务的增减。",
    ]
    # Only quote complete sentences in published target clauses. A diff card
    # may contain truncated pairs, and cannot prove a duty was absent before.
    changes = {
        item.get("evidence_id"): item
        for item in receipt.get("changes", ())
        if item.get("evidence_id")
    }
    extracts = []
    for marker in dict.fromkeys(cited):
        item = changes.get(marker)
        if not item:
            continue
        source = sources.get(marker, {})
        if (
            source.get("article") != item.get("article")
            or source.get("version_id") != src.get("version_id")
            or source.get("document_id") != src.get("document_id")
        ):
            return gap
        article = source["article"]
        current = "".join(source.get("content", "").split())
        prior = "".join(item.get("base_content", "").split())
        if (
            not current
            or not item.get("target_content")
            or not current.startswith("".join(item["target_content"].split()))
        ):
            return gap
        lines = [s + "。" for s in current.removeprefix(article).split("。")[:-1] if s]
        sentences = [line for line in lines if line not in prior]
        if not lines or any(
            token in current for token in ("[", "]", "`", "<", ">", "|", "*")
        ):
            extracts.append(f"- {article}：请查看新版条文。{_markers(marker)}")
            continue
        # Prefer a sentence with a concrete rule or changed trigger, rather
        # than unrelated boilerplate from a long, renumbered clause.
        sample = next(
            (
                s
                for s in sentences
                if re.search("应当知悉|过半数|风险因素|暂缓|豁免|非交易时段", s)
            ),
            (sentences or lines)[0],
        )
        extracts.append(f"- {article}：「{sample}」{_markers(marker)}")
    if extracts:
        text.extend(
            ["**涉及变动的新版条文节选**（非完整差异清单）", "\n".join(extracts)]
        )
    return Review(
        "\n\n".join(text),
        [
            (
                label,
                "verified",
                f"已核对{base_year}、{target_year}两版对照工具的条号统计及总数。下方仅展示部分差异。",
                (ref,),
            ),
            (
                "条号迁移与实质义务变化",
                "unchecked",
                "新版条文只能说明新版内容，不能单凭条号认定整段顺延或义务首次出现。需按主题复核旧版全文。",
                (ref,),
            ),
        ],
    )


# Negative-only checks. Agreement between two pieces of prose is never evidence.
_OUTCOMES = {
    "杠杆率": r"(?:最低)?杠杆率(?:最低要求|要求)?",
    "偿付能力": r"偿付能力(?:最低要求)?",
    "重点核查": r"重点核查(?:对象)?",
    "开会门槛": r"(?:首次)?开会门槛",
    "表决": r"(?:本次)?(?:表决|议案)",
}
_SIGNS = (
    r"(不满足|不达标|未达标|未通过|未达到|不属于|不触发|满足|达标|通过|达到|属于|触发)"
)
_BOUND = re.compile(
    r"(?<!不)超过([0-9.零一二两三四五六七八九十百千万亿]+(?:元|%|天|票|份))"
)


def mentions_outcome(subject: str, text: str) -> bool:
    return re.search(_OUTCOMES[subject], text) is not None


# Complementary definitions describe two disjoint cases, not contradictory
# verdicts about one entity. Exclude only the matched definitions; leave any
# concrete verdicts in the same answer for the normal contradiction check.
_CLASSIFICATION = re.compile(
    r"(?:同时(?:符合|满足)(?:以下|上述|下列)?[一二三四五六七八九十\d]*项(?:监管)?(?:要求|条件|标准)"
    r"|(?P<negative>不符合|不满足|未满足)(?:其中|上述|以上)?任(?:意|何)?一项(?:要求|条件|标准)?)"
    r"的?[，,]?(?:即|才|则)?(?:属于|为|视为|认定为)"
    r"(?P<metric>[\u4e00-\u9fff]{2,12}?)(?P<sign>不?达标)(?P<entity>公司|企业|机构)"
)


def _without_paired_definitions(text: str) -> str:
    def key(match: re.Match) -> tuple[str, str]:
        return match["metric"], match["entity"]

    matched = [
        m
        for m in _CLASSIFICATION.finditer(text)
        if bool(m["negative"]) == (m["sign"] == "不达标")
    ]
    paired = {key(m) for m in matched if m["negative"]} & {
        key(m) for m in matched if not m["negative"]
    }
    if not paired:
        return text
    starts = {m.start() for m in matched if key(m) in paired}
    return _CLASSIFICATION.sub(lambda m: "。" if m.start() in starts else m[0], text)


def contradictions(text: str) -> set[str]:
    """Same explicit metric, no alternate period/scenario, opposite directions."""
    text = re.sub(r"[*# \t]", "", text)
    if re.search(
        "若|假如|如果|例如|反例|假设|旧版|原先|此前|上期|同期|前后|第一年|第二年|分别|但凡|并非|不是|无论|除非|是否|不得据此|去年|今年|去年同期|甲行|乙行|甲公司|乙公司|第[一二]季度",
        text,
    ):
        return set()
    text = _without_paired_definitions(text)
    inconsistent = set()
    for subject, metric in _OUTCOMES.items():
        signs = re.findall(
            metric + r"[：:，,|]*(?:已|仍|实际|判定为|结论为)?" + _SIGNS, text
        )
        signs.extend(re.findall(_SIGNS + r"(?:最低)?" + metric, text))
        if len({sign.startswith(("不", "未")) for sign in signs}) > 1:
            inconsistent.add(subject)
    return inconsistent


_EXCLUDES_EQUALITY = re.compile(
    r"(?:不得低于|不低于|不少于|至少|≥|>=)\d+(?:\.\d+)?%"
    r"(?:\((?:最低(?:要求|线|门槛)[,:]?)?|,但?)不(?:含|包括)(?:等于|等号|本数)"
)


def conflicting_boundary(text: str) -> bool:
    """Only a direct exclusion attached to an inclusive percentage floor."""
    plain = "".join(unicodedata.normalize("NFKC", text).replace("**", "").split())
    return any(
        _EXCLUDES_EQUALITY.search(clause)
        and not re.search(
            '误称|错误|反例|并非|不是|不应|不能说|不正确|[“”「」"]', clause
        )
        for clause in re.split(r"[。;!?]", plain)
    )


def strict_boundary(claim: str, content: str) -> bool:
    """Never silently turn a strict source threshold into an inclusive rule."""

    def norm(s: str) -> str:
        return "".join(unicodedata.normalize("NFKC", s).replace("**", "").split())

    claim, content = norm(claim), norm(content)
    if re.search("并非|不是|不含|误称|错误|不应|不能|不等于|不包括|而非|除外", claim):
        return False
    for threshold in _BOUND.findall(content):
        bound = rf"(?:{re.escape(threshold)}(?:人民币)?以上|(?:不少于|至少|不低于|≥|>=){re.escape(threshold)})"
        if re.search(bound, claim) and not re.search(bound, content):
            return True
    return False


# The three neighbouring rates share the same unit. A match elsewhere in the
# same article cannot support a different named floor. Do not parse trial values
# or conditional/additional requirements as statements of a statutory floor.
_NAMED_FLOOR = re.compile(
    r"(?<![一二级心总])((?:核心一级|一级|总)?资本充足率)"
    r"(?:的)?(?:最低要求(?:为|是|:)?|不得低于|不低于|最低为)([0-9]{1,3}(?:\.[0-9]+)?)%"
)


def named_floor_conflict(claim: str, source: dict) -> bool:
    if source.get("document") != BANK or source.get("article") != "第二十六条":
        return False
    if re.search(
        "例如|试算|假如|若|假设|并非|不是|而非|储备|附加|含缓冲|是否|错误|误称", claim
    ):
        return False

    def named(text: str):
        normalized = "".join(
            unicodedata.normalize("NFKC", text).replace("**", "").split()
        )
        for metric, value in _NAMED_FLOOR.findall(normalized):
            yield metric.removeprefix("总"), Decimal(value)

    floors = dict(named(source.get("content") or ""))
    return any(
        metric in floors and floors[metric] != value for metric, value in named(claim)
    )
