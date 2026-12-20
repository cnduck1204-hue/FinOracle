"""Small closed grammar for case inputs. Unconsumed text goes to ReAct.

Do not mine arbitrary numbers from prose or treat tool calls as user facts.
Amounts below are normalized to 亿元, votes to individual votes. Unsupported
units, negation, alternate scenarios, extra tasks or duplicate roles fail shut.
"""

import re
import unicodedata
from decimal import Decimal

from app.agent.regulatory_evidence import BANK, FUND, INSURANCE, RISK

_NUM = r"([0-9]{1,18}(?:\.[0-9]{1,18})?)"
_AMOUNT = r"(?:为|是|:)?" + _NUM + r"亿元?"
_RATIO = r"(?:为|是|:|正好|恰好)?" + _NUM + "%"
_COMMON = re.compile(
    r"[,;:、。?!]|某|一家|一笔|一只|请问|请|计算|测算|判断|分别|是否|能否|达标|过线|满足|达到|"
    r"条件|要求|多少|差额|差|缺口|不足|最低|按|依据|依|《|》|下|吗|和|与|及|的|是|为|多少|还|只看"
)


class _Slots:
    def __init__(self, text: str):
        self.text = text
        self.values: dict[str, str] = {}

    def take(self, key: str, pattern: str, default: str = "yes") -> None:
        # Remove only one occurrence. A duplicate (including the same amount)
        # leaves a number or role in the residual and cannot enter this path.
        if match := re.search(pattern, self.text):
            self.values[key] = match[1] if match.lastindex else default
            self.text = self.text[: match.start()] + "," + self.text[match.end() :]

    def complete(self, vocabulary: re.Pattern) -> bool:
        pos = 0
        while pos < len(self.text):
            token = vocabulary.match(self.text, pos) or _COMMON.match(self.text, pos)
            if not token:
                return False
            pos = token.end()
        return True


_BANK_WORDS = re.compile(
    r"(?:商业银行)?资本管理办法|(?:2023年)?资本办法|未调整的标准|因不到5000亿元|只能归|正文|仅考察|底线|正好够|第六条|第三十条|第二十六条|非系统重要性|(?:商业)?银行|"
    r"第一档|第二档|第三档|机构档次|属于|第几档|哪一档|哪档|分档|通常标准|并表口径|并表|"
    r"若不是|哪项|能直接把它列为|若另确认适用|杠杆率|资本缺口|净额|有余|还是|亿元|几|"
    r"分母固定|固定分母|分母不变时|分母不变|一级资本充足率|报表上|只比|各自|线|哪一项|要补|个百分点"
)


def _bank(q: str) -> dict[str, str] | None:
    if "杠杆率" in q and re.search(
        r"机构档次|哪一?档|分档|第几档|属于|第六条|第一档.*第二档|第二档.*第一档", q
    ):
        return None
    slots = _Slots(q)
    v = slots.values
    slots.take("capital", r"一级资本净额" + _AMOUNT)
    slots.take("assets", r"调整后表内外资产(?:余额)?" + _AMOUNT)
    slots.take("overseas", r"境外债权债务(?:余额)?" + _AMOUNT)
    slots.take(
        "partial", r"境外债权(?:为)?零[,、]境外债务(?:一栏)?(?:空白|未知|未提供)"
    )
    if "境外债权债务" in slots.text:
        if "overseas" in v:
            return None
        slots.take("overseas", r"境外债权债务(?:余额)?(?:为)?零", "0")
        slots.take("missing", r"境外债权债务(?:余额)?(?:未知|未提供|不详)")
    if "overseas" in v and ("missing" in v or "partial" in v):
        return None
    slots.take(
        "tier1_ratio", r"杠杆率(?:和|与|、)一级资本充足率(?:均|都)(?:写了|为)?" + _RATIO
    )
    if "tier1_ratio" in v:
        if len(v) != 1 or "最低" not in q or "第三档" in q:
            return None
        v["leverage"] = v["tier1_ratio"]
    else:
        if Decimal(v.get("assets", 0)) <= 0 or "一级资本充足率" in q:
            return None
        leverage = "杠杆率" in q
        if leverage:
            if "capital" not in v or ("第三档" in q and "确认适用第三十条" not in q):
                return None
            v["leverage"] = "computed"
        if not leverage or "partial" in v or "overseas" in v or "missing" in v:
            if not re.search("档|第六条", q) or ("capital" in v and not leverage):
                return None
            if leverage and "确认适用第三十条" not in q:
                return None
            v["tier"] = "yes"
    if "leverage" in v and re.search("第[一二]档", q):
        v["known_tier"] = "yes"
    if "因不到5000亿元" in q and (
        Decimal(v.get("assets", 0)) >= 5000 or "tier" not in v
    ):
        return None
    return v if slots.complete(_BANK_WORDS) else None


_INSURANCE_WORDS = re.compile(
    r"保险公司偿付能力管理规定|保险公司|偿付能力|第二十三条|第八条|重点核查对象|重点核查|核查|属于|公司|会被列为|数值"
)


def _insurance(q: str) -> dict[str, str] | None:
    slots = _Slots(q)
    for key, role in (
        ("core", "核心资本"),
        ("actual", "实际资本"),
        ("minimum", "最低资本"),
    ):
        slots.take(key, role + _AMOUNT)
    for key, role in (("core_pct", "核心"), ("actual_pct", "综合")):
        slots.take(key, role + r"(?:偿付能力)?充足率" + _RATIO)
    slots.take("rating", r"风险综合评级(?:为|是|:)?(AAA|AA|A|BBB|BB|B|C|D)类?")
    if re.search("差|缺口|机构|措施|处罚|调整|是否为?[A-D]|能否为?[A-D]", q) or q.count(
        "保险公司"
    ) > (2 if INSURANCE in q else 1):
        return None
    v = slots.values
    if v.keys() & {"core", "actual", "minimum"}:
        if (
            Decimal(v.get("minimum", "0")) <= 0
            or not v.keys() & {"core", "actual"}
            or v.keys() & {"core_pct", "actual_pct"}
        ):
            return None
    elif not v.keys() & {"core_pct", "actual_pct"}:
        return None
    return v if slots.complete(_INSURANCE_WORDS) else None


_RISK_WORDS = re.compile(
    r"(?:商业银行)?金融资产风险分类办法|商业银行|贷款|本金|利息|无破产清算|仅凭这些事实|现有事实|风险分类|分类|"
    r"应归|归为|归入|哪一类|哪类|已强制|损失类|到底|到|据此确定|未来能收回|钱|底线|下限|"
    r"分别看|天数|减值|这两项合看|在哪|直接定损失|能凭"
)


def _risk(q: str) -> dict[str, str] | None:
    if re.search(
        r"(?:是否|能否|未确认|不确定)(?:已|未|为)[^，,。]{0,6}信用减值|信用减值(?:吗|了?\?)",
        q,
    ):
        return None
    slots = _Slots(q)
    v = slots.values
    slots.take("days", r"逾期(?:为|正好|恰好)?([0-9]{1,4})天")
    if "days" not in v:
        slots.take("days", "尚?未逾期", "0")
    slots.take("technical", r"(?:操作性|技术性)(?:原因)?(?:导致的)?")
    slots.take("impaired", "已(?:经)?(?:发生)?信用减值")
    if "impaired" not in v:
        slots.take("impaired", "未(?:发生)?信用减值", "no")
    if "impaired" not in v:
        slots.take(
            "impaired",
            r"(?:是否(?:已)?发生)?信用减值(?:未知|未确认|不详)|未确认(?:是否)?(?:发生)?信用减值",
            "unknown",
        )
    slots.take("collateral_pct", "预期信用损失占抵押物估值" + _RATIO)
    if "collateral_pct" in v:
        # Restating a distractor in a question does not make it the book ratio.
        slots.text = slots.text.replace("能凭" + v["collateral_pct"] + "%", "能凭", 1)
    prefix = "" if "collateral_pct" in v else "预期信用损失"
    slots.take("loss", prefix + r"(?:占|为)(?:该贷款|其)?账面余额(?:的)?" + _RATIO)
    if int(v.get("days", 0)) > 3650 or Decimal(v.get("loss", 0)) > 100:
        return None
    if (not v.keys() & {"days", "loss"} and v.get("impaired") != "yes") or (
        "technical" in v and "days" not in v
    ):
        return None
    # A short delay without a stated cause cannot rule out the exception.
    if (
        0 < int(v.get("days", 0)) <= 7
        and "technical" not in v
        and v.get("impaired") != "yes"
    ):
        return None
    if "未来能收回" in q:
        v["recovery"] = "yes"
    return v if slots.complete(_RISK_WORDS) else None


_FUND_WORDS = re.compile(
    r"(?:中华人民共和国)?证券投资基金法|第八十七条|公募基金|基金份额持有人大会|持有人大会|大会|"
    r"第一次|首次|召开|开会|能开|通过后向谁备案|公告|通过|表决|赞成|提案|每份一票|投|对|票|"
    r"逐步验算|两次|够不够开|能否|能|过|召集人决定不再就原事项召集|仅|这个决定本身|违反强制义务|何时才可重开"
)
_COUNT = r"([0-9]{1,16}万?)"


def _fund(q: str) -> dict[str, str] | None:
    if "公募基金" not in q or not re.search("首次|第一次", q):
        return None
    slots = _Slots(q)
    v = slots.values
    slots.take("attendance_pct", r"参加者代表基金总份额的(\d{1,3})%")
    if "attendance_pct" in v:
        v.update(total="100", first=v["attendance_pct"])
    else:
        slots.take("total", r"(?:总份额|共)" + _COUNT + "份?")
        slots.take(
            "first",
            r"(?:首次|第一次)(?:持有人大会|大会)?(?:仅有|到会代表|有代表|出席)?"
            + _COUNT
            + r"份(?:出席|的持有人参加)?",
        )
    if not {"first", "total"} <= v.keys():
        return None
    slots.take(
        "matter",
        r"更换(?:基金)?(?:管理人|托管人)|提前终止基金合同|转换基金的运作方式|与其他基金合并",
        "special",
    )
    if "matter" not in v:
        slots.take("matter", "普通决议|一般事项", "ordinary")
    # A shortfall or proposed minimum must not become observed votes.
    if re.search(r"(?:差|不足|最低|达到|还)\d+万?票", q):
        return None
    slots.take("votes", r"(?:有)?" + _COUNT + r"(?:份投赞成票|票赞成)")
    if "votes" not in v:
        slots.take("votes", r"(?:获)?赞成(?:票数?)?(?:为|是|:)?" + _COUNT + "票")
    if "votes" not in v:
        slots.take(
            "missing_votes", r"(?:赞成票数?(?:未知|未提供|不详|空白)|未提供赞成票数?)"
        )
    slots.take(
        "months",
        r"(?:按)?原公告(?:开会)?时间(?:往)?后([四五六456])个月,?(?:召集人)?(?:依法)?就原(?:有的)?[,]?(?:提案|事项)(?:依法)?(?:重开|再召集|重新召集)",
    )
    if "months" in v:
        slots.take("second", r"到会(?:持有人)?代表" + _COUNT + "份")
        if "second" not in v:
            return None
    if not slots.complete(_FUND_WORDS) or ("months" in v and "attendance_pct" in v):
        return None
    for key in ("total", "first", "second", "votes"):
        if key in v and v[key].endswith("万"):
            v[key] = str(int(v[key][:-1]) * 10000)
    total, first = int(v["total"]), int(v["first"])
    if (
        total <= 0
        or first > total
        or (first * 2 >= total and re.search("重开|不再就原事项召集", q))
        or ("second" in v and (first * 2 >= total or int(v["second"]) > total))
    ):
        return None
    if "votes" in v:
        if "attendance_pct" in v or int(v["votes"]) > int(v.get("second", v["first"])):
            return None
    elif re.search("表决|通过|赞成|提案", slots.text) or "matter" in v:
        v["missing_votes"] = "yes"
    return v


def extract_inputs(question: str) -> tuple[str, dict[str, str]] | None:
    if not question or len(question) > 350 or re.search(r"\d\s+\d", question):
        return None
    q = "".join(unicodedata.normalize("NFKC", question).split())
    # A named statute is a constraint, never optional decoration. Require
    # one recognized title, not a sequence of otherwise admissible words.
    titles = re.findall(r"《([^《》]+)》", q)
    if len(titles) > 1 or q.count("《") != len(titles) or q.count("》") != len(titles):
        return None
    for document, trigger, parse in (
        (BANK, "调整后表内外资产|杠杆率", _bank),
        (RISK, "信用减值|预期信用损失|贷款.*逾期", _risk),
        (INSURANCE, "保险公司|偿付能力", _insurance),
        (FUND, "公募基金", _fund),
    ):
        if re.search(trigger, q):
            if titles and titles[0] not in {
                document,
                document.removeprefix("中华人民共和国"),
            }:
                return None
            if (
                q.count(document) > 1
                or len(re.findall(r"第[一二三四五六七八九十]+条", q)) > 1
            ):
                return None
            values = parse(q)
            return (document, values) if values else None
    return None
