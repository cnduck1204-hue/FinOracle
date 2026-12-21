"""Frozen display experiment, not a ranker. No labels, candidate lists or sort keys at inference."""

import re
from dataclasses import dataclass
from datetime import date

from app.rag.parsing.text_utils import CHINESE_NUMERAL, chinese_number
from app.schemas.search import SearchResult
from eval import study_search_269100f as prod

# Ordinal bands for comparability only; no probability interpretation.
BANDS = ("low", "medium", "high")
DATE = re.compile(r"(?:19|20)\d\d年(?:\d{1,2}月(?:\d{1,2}日)?)?")
BOILER = re.compile(
    r"分别|请问|根据|按照|规定|哪些|多少|有什么|是什么|如何|怎么|是否|能否|可否|有何|什么|原文|全文|要求|现行|具体|内容|本法|本条"
)
EXCEPTION = re.compile(
    r"例外|除外|豁免|不适用|免除|但书|除.{1,18}外|不受.{0,15}限制|但(?:是|有|下列)"
)
NEGATION = re.compile(
    r"禁止|不得|不应|不可|不许|不能|不必|无须|不需要|不允许|严禁|无需"
)
ROLE = re.compile(
    r"[\u4e00-\u9fff]{2,4}(?:机构|银行|公司|企业|部门|机关|组织|人员|投资者|持有人|申请人|责任人)"
)
QUANTITY = re.compile(
    rf"({CHINESE_NUMERAL}(?:\.\d+)?)(个工作日|工作日|个月|日|天|年|元|%)"
)


@dataclass(frozen=True)
class Query:
    text: str
    day: date
    mode: str = "current"
    explicit: bool = False


def baseline(q: Query, hit: SearchResult):
    value = prod.compute_hit_confidence(
        hit, query=q.text, as_of=q.day, temporal_mode=q.mode, explicit_date=q.explicit
    )
    return value.model_dump()


def date_check(q: Query, text: str, hit: SearchResult) -> str:
    v = hit.version
    start, end = v.effective_date, v.expiry_date
    if not start or v.validity_status == "unknown" or (end and end <= start):
        return "登记日期或状态待核"
    if not q.explicit and prod._YEAR.search(text):
        return "查询含年份，须核对指定版本与适用日"
    if q.mode == "upcoming" or re.search(r"未来|尚未生效|即将生效", text):
        return "尚未生效，不代表现行" if start > q.day else "日期不符"
    if start > q.day or (end and q.day >= end):
        return "日期不符"
    if v.validity_status != "effective" and not (
        end and v.validity_status in ("repealed", "amended") and q.mode == "historical"
    ):
        return "登记状态与适用期待核"
    if not q.explicit and prod._HISTORY.search(text):
        return "需确认历史版本"
    return "基准日在登记期间内"


def quantities(text: str) -> set[tuple[str, str]]:
    return {
        (str(chinese_number(n)) if "." not in n else n, unit.removeprefix("个"))
        for n, unit in QUANTITY.findall(text)
    }


def features(q: Query, hit: SearchResult) -> dict:
    text, body = prod._text(q.text), prod._text(hit.content)
    identity = prod._identity(hit)
    title = identity[0]
    targets = prod._targets(text)
    matched = [t for t in targets if prod._matches(t, identity)]
    exact = bool(title and title in text and any(a for _, a in matched))
    wrong = bool(targets and not matched) or bool(
        title and any(f"{title}({s})" in text for s in ("试行", "暂行", "草案"))
    )
    # Compare question topic to body, not the heading or repeated book title.
    topic = prod._TITLE.sub(" ", text)
    if title:
        topic = topic.replace(title, " ")
    topic = prod._ARTICLE_LIST.sub(" ", prod._ARTICLE.sub(" ", topic))
    topic = DATE.sub(" ", topic)
    tokens = re.findall(r"[\u4e00-\u9fff]+|[a-z0-9%]+", BOILER.sub(" ", topic))
    grams = {t[i : i + 2] for t in tokens for i in range(len(t) - 1)}
    shared = sorted(g for g in grams if g in body)
    ratio = len(shared) / max(1, len(grams))
    checks = []
    if not body or "�" in body:
        checks.append("缺正文或存在替代字符")
    if prod._FORMULA_GAP.search(body):
        checks.append("公式引导语后缺公式")
    if "目录" in (hit.heading, hit.section, hit.chapter) or body.startswith("目录"):
        checks.append("目录而非正文")
    if any(
        not prod._has_attachment(hit, chinese_number(n))
        for n in prod._ATTACHMENT.findall(text)
    ):
        checks.append("未见指定独立附件正文")
    if EXCEPTION.search(topic) and not EXCEPTION.search(body):
        checks.append("未见相应例外表达")
    if NEGATION.search(topic) and not NEGATION.search(body):
        checks.append("否定表述待核")
    if quantities(topic) - quantities(body):
        checks.append("数值或单位未完全对应")
    roles = ROLE.findall(topic)
    if roles and not any(role[-4:] in body for role in roles):
        checks.append("主体词尾未对应")
    if not exact and any(a and not t for t, a in matched):
        checks.append("仅凭条号无法确认制度")
    if grams and not shared:
        checks.append("去掉定位词后无相同二元组")
    route_reasons = []
    strength = prod._signals(hit, route_reasons)
    day = date_check(q, text, hit)
    return dict(
        location="不符"
        if wrong
        else "制度与条号"
        if exact
        else "部分"
        if matched
        else "未指定",
        day=day,
        shared=shared,
        grams=len(grams),
        ratio=ratio,
        channels=route_reasons,
        strength=strength,
        checks=checks,
    )


def guard(f):
    if f["location"] == "不符" or f["day"] == "日期不符":
        return 0
    if f["day"] != "基准日在登记期间内" or f["checks"]:
        return 1
    return 2


def rule(f):
    n, ratio = len(f["shared"]), f["ratio"]
    if f["location"] == "制度与条号" and (not f["grams"] or ratio >= 0.20):
        level, reason = 2, "明确定位且未提取主题词或主题重合至少两成"
    elif n >= 4 and ratio >= 0.55:
        level, reason = 2, "至少四个正文二元组且重合过半"
    elif n >= 3 and ratio >= 0.35 and f["strength"] >= 75:
        level, reason = 2, "逐路信号较强且至少三个正文二元组、重合达35%"
    elif n >= 2 or f["strength"] >= 55 or f["location"] == "制度与条号":
        level, reason = 1, "有定位、逐路线索或至少两个正文二元组"
    else:
        level, reason = 0, "正文与逐路线索弱，仍可查阅"
    return {
        "level": BANDS[min(level, guard(f))],
        "trigger": reason,
        "ceiling": BANDS[guard(f)],
    }


def bucket(f):
    return int(f["ratio"] >= 0.2) + int(f["ratio"] >= 0.5)


def fit_ordinal(observations):
    """Tiny binned isotonic control: only known-version archive/dev. No probability output."""
    blocks = []
    for b in range(3):
        ys = [y for x, y in observations if x == b]
        blocks.append(([b], 1 + sum(ys), 2 + len(ys)))  # one pseudo-count per class
        while len(blocks) > 1:
            left, p, m = blocks[-2]
            right, r, n = blocks[-1]
            if p * n <= r * m:
                break
            blocks[-2:] = [(left + right, p + r, m + n)]
    return [
        BANDS[0 if 5 * p < n else 2 if 5 * p >= 3 * n else 1]
        for ids, p, n in blocks
        for _ in ids
    ]


def ordinal(f, mapping):
    b = bucket(f)
    return {
        "level": BANDS[min(BANDS.index(mapping[b]), guard(f))],
        "bin": b,
        "prior": mapping[b],
    }


def dimensions(a, b, f):
    """D has no overall number. Operational proxy: '优先核原文' requires two high bands."""
    high = a["level"] == b["level"] == "high"
    low = a["level"] == b["level"] == "low"
    return {
        "match": a["level"],
        "locator": f["location"],
        "date": f["day"],
        "attention": f["checks"],
        "action": "优先核原文，非结论"
        if high
        else "弱线索，不排除"
        if low
        else "关联待核，不能判定直接支持",
    }


def assess(q, hit, mapping):
    a = baseline(q, hit)
    f = features(q, hit)
    b = rule(f)
    return {
        "A": a,
        "B": b,
        "C": ordinal(f, mapping),
        "D": dimensions(a, b, f),
        "features": f,
    }
