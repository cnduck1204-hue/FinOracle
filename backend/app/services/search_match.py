"""Post-ranking display only. The score measures query match, not legal support.

Never reads the final sort key, the other hits or their count. Scope is computed
separately over returned material, not inferred from the distribution of scores.
"""

import math
import re
from datetime import date
from unicodedata import normalize

from app.db.base import business_today
from app.rag.parsing.text_utils import CHINESE_NUMERAL, chinese_number, compact
from app.schemas.search import (
    SearchConfidence,
    SearchCoverage,
    SearchResponse,
    SearchResult,
    SearchVersion,
)
from app.services.temporal import TemporalMode

_ARTICLE = re.compile(rf"第({CHINESE_NUMERAL})条(?:之({CHINESE_NUMERAL}))?")
_TITLE = re.compile(r"《([^《》]+)》")
_ARTICLE_LIST = re.compile(rf"第({CHINESE_NUMERAL}(?:、第?{CHINESE_NUMERAL})+)条")
_CURRENT = re.compile(r"现行|当前|仍有效|最新")
_YEAR = re.compile(r"(?<!\d)((?:19|20)\d\d)(?!\d)")
_AMBIGUOUS_YEAR = re.compile(
    r"文号|令第|[〔\[(](?:19|20)\d\d[〕\])]|年(?:版|修订|发布|颁布|第|初|末|前|后|底|\d+月)"
)
_ATTACHMENT = re.compile(rf"附件({CHINESE_NUMERAL})")
_FORMULA_GAP = re.compile(r"公式(?:如下|为)?[:：]\s*$")
_BARE_REGULATION = re.compile(
    r"(?:^|[\s，,、；;：:])([\u4e00-\u9fff]{4,40}(?:监督管理办法|暂行办法|管理办法|实施细则|监管规定|实施办法|条例|准则|规则))(?=$|[\s，,、；;的]|中|第)"
)
_HISTORY = re.compile(r"历史|原版|旧版|已废止|废止前|试行版")
_EXCEPTION = re.compile(r"例外|除外|豁免|不适用|免除|但书")
_EXCEPTION_CLAUSE = re.compile(r"但是|不受[^,;。]{1,18}限制")
_EXCLUDES_ARTICLE = re.compile(
    r"(?<!并非)(?<!不是)(?<!不得)(?<!不能)不适用本(?:法|办法|条例|规定|规则|细则)"
    + _ARTICLE.pattern
)
_ASK_AMOUNT = re.compile(
    r"(?:多少|几)[万亿]?(?:人民币|[美港欧日]?元)|(?:金额|数额|罚款|费用)(?:是|为)?多少(?!倍|成|%|个?百分点)"
)
_NUMBER_END = r"[零〇一二三四五六七八九十百千万亿两\d]"
_AMOUNT = re.compile(rf"{_NUMBER_END}(?:人民币|[美港欧日]?元)|人民币{_NUMBER_END}")
_DURATION_UNIT = r"个?(?:自然日|交易日|工作日|营业日|日|天|小时|分钟|月|年)"
_ASK_DURATION = re.compile(rf"(?:多少|几){_DURATION_UNIT}")
_DURATION = re.compile(rf"(?:{_NUMBER_END}|半){_DURATION_UNIT}|立即|即日|当日|次日")


def _text(text: str) -> str:
    return compact(normalize("NFKC", text)).casefold()


def _article(match: re.Match) -> str:
    suffix = f"之{chinese_number(match[2])}" if match[2] else ""
    return f"第{chinese_number(match[1])}条{suffix}"


def _title(text: str) -> str:
    # Only the jurisdiction prefix is optional. Preserve qualifiers such as 试行.
    return _text(text).strip("《》").removeprefix("中华人民共和国")


def _identity(item: SearchResult) -> tuple[str, str]:
    label = _text(item.article)
    match = _ARTICLE.match(label)
    return _title(item.document.title), _article(match) if match else label


def _targets(query: str) -> list[tuple[str, str]]:
    """Only explicit locators. Bind an article to the preceding quoted title.

    Do not treat a reference inside the body as an article heading.
    """
    targets = []
    title = ""
    # 第十九、二十条 is two requested locations, not one weak topic signal.
    query = _ARTICLE_LIST.sub(
        lambda m: "".join(f"第{n}条" for n in re.split("、第?", m[1])), query
    )
    # Accept 《办法》12条 without interpreting counts elsewhere as locations.
    query = re.sub(r"(?<=》)([1-9]\d{0,3})条(?!件|款|例)", r"第\1条", query)
    parts = _TITLE.split(query)
    for idx in range(0, len(parts), 2):
        if idx:
            title = parts[idx - 1]
        articles = [_article(m) for m in _ARTICLE.finditer(parts[idx])]
        targets.extend((title, a) for a in articles)
        if title and not articles:
            targets.append((title, ""))
    return targets


def _matches(locator: tuple[str, str], identity: tuple[str, str]) -> bool:
    title, article = locator
    return (not title or _title(title) == identity[0]) and (
        not article or article == identity[1]
    )


def _exclusion_reference(
    query: str, body: str, targets: list[tuple[str, str]], title: str
) -> bool:
    # An explicit exception elsewhere in the SAME instrument can be relevant
    # to applicability. Never count the cross-reference as the article itself.
    if len(targets) != 1 or not title or _title(targets[0][0]) != title:
        return False
    if not (
        _EXCEPTION.search(query)
        or re.search(r"是否适用|还(?:要|需|应)?(?:按|依|照|适用)|能否适用", query)
    ):
        return False
    return any(_article(m) == targets[0][1] for m in _EXCLUDES_ARTICLE.finditer(body))


def _temporal(version: SearchVersion, day: date) -> str:
    start, end, status = (
        version.effective_date,
        version.expiry_date,
        version.validity_status,
    )
    if start and end and start >= end:
        return "生效日与失效日冲突，请核对原件"
    if start and day < start:
        return "尚未生效"
    if end and day >= end:
        return "已废止，已到失效日" if status == "repealed" else "已到失效日"
    if status in ("repealed", "amended"):
        state = "当前已废止" if status == "repealed" else "当前已修订"
        return state + (
            "，基准日在登记有效期内" if start and end else "，请核对适用期间"
        )
    if status == "not_yet_effective":
        return "登记尚未生效，请核对日期" if not start else "生效日已到，登记状态待核对"
    if status == "unknown":
        return "时效待核对"
    return "登记有效" if start else "登记有效，缺少生效日"


def _year_intent(q: str, day: date, explicit_date: bool) -> tuple[int | None, str]:
    """Never change retrieval dates; a bare year or document number is not a date."""
    years = set(_YEAR.findall(q))
    if not years:
        return None, ""
    if explicit_date:
        return None, "按指定基准日判断，未用检索词中的年份替代该日期"
    year = next(iter(years))
    if (
        len(years) != 1
        or f"{year}年" not in q
        or int(year) >= day.year
        or _AMBIGUOUS_YEAR.search(q)
        or _CURRENT.search(q)
    ):
        return None, "年份可能是文号、版本或范围，未推定适用日期，请核对基准日"
    note = f"按登记期间与{year}年是否相交匹配，未指定具体日期；不改变筛选范围"
    return int(year), note


def _overlaps_year(version: SearchVersion, year: int) -> bool | None:
    start, end = version.effective_date, version.expiry_date
    if start and end and start >= end:
        return None
    if (start and start.year > year) or (end and end <= date(year, 1, 1)):
        return False
    if not start or (not end and version.validity_status != "effective"):
        return None
    return True


def _day_matches(
    version: SearchVersion, day: date, mode: TemporalMode | None, query: str
) -> bool:
    start, end = version.effective_date, version.expiry_date
    if start and end and start >= end:
        return False
    if mode == "upcoming" or re.search(r"未来|尚未生效|即将生效", query):
        return bool(start and day < start)
    if start and day < start:
        return False
    if _CURRENT.search(query):
        if version.validity_status != "effective" or not start:
            return False
    elif _HISTORY.search(query):
        return True
    if end and day >= end:
        return False
    if version.validity_status in ("repealed", "amended"):
        # In historical replay the registry describes today's status, not the
        # requested date. Do not extrapolate a missing effective interval.
        return bool(start and end and start <= day < end)
    return version.validity_status != "not_yet_effective"


def _rerank(item: SearchResult) -> float | None:
    raw = item.rerank_score
    if raw is None or not math.isfinite(raw):
        return None
    if item.rerank_score_domain == "probability" and 0 <= raw <= 1:
        return raw
    if item.rerank_score_domain == "logit":
        return 1 / (1 + math.exp(-max(-40.0, min(40.0, raw))))
    return None


def _signals(item: SearchResult, reasons: list[str]) -> float:
    # Milvus COSINE [-1, 1]. Smoothly interpolate rather than jumping at
    # .63/.68/.75. BM25 is query dependent: only use reciprocal position.
    ds = item.dense_score
    dr, kr = item.dense_rank or 0, item.keyword_rank or 0
    if dr > 0 and ds is not None and math.isfinite(ds) and -1 <= ds <= 1:
        strength = min(1.0, max(0.0, (ds - 0.35) / 0.50))
        value = 10 + 70 * strength + 6 / dr
        if kr > 0:
            # Retain some weight for dual-channel hits deeper in the list
            # when semantic evidence is strong, not just the two first places.
            value += 10 * (strength**2 + (1 - strength**2) / kr)
            reasons.append("同一片段同时命中语义和关键词")
        else:
            reasons.append("仅语义匹配，缺少关键词命中")
    elif kr > 0:
        value = 30 + 15 / kr
        reasons.append("仅有关键词命中，缺少可用的语义分")
    elif dr > 0:
        value = 20 + 10 / dr
        reasons.append("语义分缺失或无效，仅参考召回位置")
    elif item.visual_rank:
        value = 45
        reasons.append("命中页面图像，需打开原页核对")
    elif item.graph_rank:
        value = 40 if item.retrieval_source == "graph_direct_citation" else 30
        reasons.append("由知识图谱关联补入，需核对关联内容")
    elif item.retrieval_source == "structural_neighbour":
        value = 30
        reasons.append("同节邻近条文，非直接命中")
    else:
        value = 0
        reasons.append("缺少逐路匹配信号")
    rerank = _rerank(item)
    if rerank is not None:
        value = 0.35 * value + 65 * rerank
        reasons.append("精排相关性较弱" if rerank < 0.4 else "已结合精排相关性")
    elif item.rerank_score is not None or item.rerank_rank is not None:
        reasons.append("精排分缺失或口径未确认，未计入")
    return value


def _has_body(text: str) -> bool:
    # A failed text extraction can leave just Unicode replacement characters.
    return bool(text.replace("\ufffd", "").strip())


def _has_attachment(item: SearchResult, number: int) -> bool:
    # A table of contents, main-body reference or empty stub is not an attachment.
    title = _identity(item)[0]
    return bool(
        _has_body(item.content)
        and "目录" not in title
        and any(chinese_number(m[1]) == number for m in _ATTACHMENT.finditer(title))
    )


def compute_hit_confidence(
    result: SearchResult,
    *,
    query: str = "",
    as_of: date | None = None,
    temporal_mode: TemporalMode | None = None,
    explicit_date: bool = False,
) -> SearchConfidence:
    """0–100 display points, not a calibrated probability or an answer rating."""
    q = _text(query)
    title, _ = identity = _identity(result)
    body = _text(result.content)
    # Bind an unquoted regulation immediately preceding a locator just like
    # a quoted one. Keep the original query for lexical scoring.
    locator_query = q
    if "第" in q and "《" not in q:
        raw = normalize("NFKC", query).strip()
        for match in reversed(list(_BARE_REGULATION.finditer(raw))):
            suffix = _text(raw[match.end(1):]).removeprefix("的")
            if _ARTICLE.match(suffix):
                name = re.sub(r"^(?:请)?(?:查询|查找|查阅|根据|依据|查)", "", match[1])
                raw = raw[:match.start(1)] + f"《{name}》" + raw[match.end(1):]
        locator_query = _text(raw)
    targets = _targets(locator_query)
    reasons: list[str] = []
    value = _signals(result, reasons)
    matched = [target for target in targets if _matches(target, identity)]
    wrong_edition = bool(title) and any(
        f"{title}({suffix})" in q for suffix in ("试行", "暂行", "草案")
    )
    if wrong_edition:
        value = min(value, 45)
        reasons.insert(0, "制度名称缺少所问版本限定，请核对版本")
    elif targets and not matched and _exclusion_reference(q, body, targets, title):
        value = 65
        reasons.insert(0, "非所问条文本身，但明确排除所问条款的适用，请核对条件")
    elif targets and not matched:
        value = min(value, 45)
        reasons.insert(0, "制度名称或条号与指定位置不符")
    elif any(a for _, a in matched):
        if title and title in q:
            value = max(value, 96)
            reasons.insert(0, "制度名称、条号均匹配")
        else:
            # Bare article numbers recur across institutions. Only count
            # lexical overlap *outside* their numbers as topic confirmation.
            topic = _ARTICLE.sub("", q)
            if any(topic[i : i + 3] in body for i in range(len(topic) - 2)):
                value = min(90, value + 10)
                reasons.insert(0, "条号和部分主题词匹配，请核对制度名称")
            else:
                value = min(75, max(value, 65))
                reasons.insert(0, "条号匹配，请核对制度名称")
    elif title and title in q:
        value = min(100, value + 4)
        reasons.insert(0, "制度名称匹配")
    elif not targets:
        raw_norm = normalize("NFKC", query).strip()
        bare_titles = [
            _text(m) for m in _BARE_REGULATION.findall(raw_norm) if len(m) >= 6
        ]
        if bare_titles and not any(bt in title or bt in body for bt in bare_titles):
            value = min(value, 65)
            reasons.insert(0, "未定位到所提制度名称，请核对是否已入库")
    if not targets and q and not _FORMULA_GAP.search(body) and not wrong_edition:
        # Multiple explicit search terms can locate different aspects of one
        # provision. Count each once; never reward repeated terms/occurrences.
        terms = set(
            re.findall(
                r"[\u4e00-\u9fffA-Za-z0-9]+", normalize("NFKC", query).casefold()
            )
        )
        if len(terms) > 1:
            matched_terms = {
                t
                for t in terms
                if len(t) >= 2 and not t.isdigit() and t in body and t != title
            }
            if matched_terms:
                value = min(100, value + min(12, 4 * len(matched_terms)))
                reasons.append(f"正文包含 {len(matched_terms)} 个不同检索词")
    if not targets and len(q) >= 4 and q in body and not wrong_edition:
        # Literal overlap is not necessarily direct support (e.g. a TOC).
        value = min(100, max(45, value + 6))
        reasons.insert(0, "正文包含完整检索词")
    elif q and not targets and not any(q[i : i + 2] in body for i in range(len(q) - 1)):
        value = min(value, 75)
        reasons.insert(0, "正文缺少连续检索词，需核对语境")
    if len(targets) == 1 and matched and value > 65:
        # An exact locator can earn 96 even without any retrieval signals. A
        # question asking for a concrete value also needs a trace of it in the
        # fragment. Don't require one article to contain a multi-article answer.
        topic = _TITLE.sub("", q)
        if _ASK_AMOUNT.search(topic) and not _AMOUNT.search(body):
            value = 65
            reasons.insert(0, "未在片段中定位到具体金额，请核对原文")
        elif _ASK_DURATION.search(topic) and not _DURATION.search(body):
            value = 65
            reasons.insert(0, "未在片段中定位到具体时长，请核对原文")
        elif (
            value > 75
            and not matched[0][1]
            and len(topic) >= 6
            and not any(topic[i : i + 2] in body for i in range(len(topic) - 1))
        ):
            value = 75
            reasons.insert(0, "去除制度名称后，正文未命中连续两个检索字符")
    if _EXCEPTION.search(q) and not (
        _EXCEPTION.search(body) or _EXCEPTION_CLAUSE.search(body)
    ):
        value = min(value, 64)
        reasons.insert(0, "未在片段中定位到所问例外")
    attachments = [chinese_number(m[1]) for m in _ATTACHMENT.finditer(q)]
    if attachments and not any(_has_attachment(result, n) for n in attachments):
        value = min(value, 60)
        reasons.insert(0, "未定位到独立附件正文")
    if "目录" in (result.heading, result.section, result.chapter) or body.startswith(
        "目录"
    ):
        value = min(value, 49)
        reasons.insert(0, "仅命中目录，请核对正文")
    if not _has_body(body):
        value = min(value, 65)
        reasons.insert(0, "缺少可比对的正文")
    elif _FORMULA_GAP.search(body):
        if len(targets) <= 1 and re.search(r"公式|如何计算|怎么算", q):
            value = min(value, 65)
        reasons.insert(0, "公式引导语后未见公式，请核对原件")
    day = as_of or business_today()
    year, _ = _year_intent(q, day, explicit_date)
    if year:
        overlap = _overlaps_year(result.version, year)
        if overlap:
            reasons.append(f"登记期间与{year}年有交集，仍需核对具体日期")
        else:
            value = min(value, 54)
            note = (
                "登记期间不覆盖"
                if overlap is False
                else "登记日期不足，不能确认是否覆盖"
            )
            reasons.insert(0, f"{note}{year}年")
    elif not _day_matches(result.version, day, temporal_mode, q):
        value = min(value, 54)
        reasons.insert(0, "适用期间与检索日期不符或需要核对")
    score = round(value)
    return SearchConfidence(
        score=score,
        level="high" if score >= 80 else "medium" if score >= 55 else "low",
        reasons=reasons,
    )


def _coverage(
    query: str, results: list[SearchResult], day: date, explicit_date: bool
) -> SearchCoverage:
    q = _text(query)
    identities = {_identity(r) for r in results}
    distinct = set()
    year, note = _year_intent(q, day, explicit_date)
    gaps = [note] if note else []
    if year and not any(_overlaps_year(r.version, year) for r in results):
        gaps.append(f"未找到可确认与{year}年有交集的版本")
    for item in results:
        _, label = _identity(item)
        key = label or _text(item.content) or item.chunk_id
        distinct.add((item.version.id, key))
    for title, article in _targets(q):
        if not any(_matches((title, article), identity) for identity in identities):
            name = f"《{title}》" if title else ""
            gaps.append(f"未定位到{name}{article}")
    for m in _ATTACHMENT.finditer(q):
        number = chinese_number(m[1])
        if not any(_has_attachment(item, number) for item in results):
            gaps.append(f"未在返回条文中定位到附件{number}正文")
    if "系统重要性银行" in q and not any(
        "系统重要性银行附加监管规定" in r.document.title and _has_body(r.content)
        for r in results
    ):
        gaps.append("系统重要性银行配套规定待核对")
    if any(_FORMULA_GAP.search(r.content) for r in results):
        gaps.append("命中条文缺少可辨识的公式，请核对原件")
    if any(not _has_body(r.content) for r in results):
        gaps.append("部分结果缺少可比对的正文")
    if any(r.temporal_note != "登记有效" for r in results):
        gaps.append("部分版本需核对适用期间")
    if not results:
        gaps.insert(0, "当前范围内未返回条文")
    return SearchCoverage(
        as_of=day,
        document_count=len({r.document.id for r in results}),
        version_count=len({r.version.id for r in results}),
        unique_hit_count=len(distinct),
        gaps=list(dict.fromkeys(gaps)),
    )


def attach_confidence(
    response: SearchResponse,
    *,
    as_of: date | None = None,
    temporal_mode: TemporalMode | None = None,
    explicit_date: bool = False,
) -> SearchResponse:
    """Recompute cheap display fields even on a legacy, fully populated cache hit."""
    day = as_of or business_today()
    enriched = [
        item.model_copy(
            update={
                "confidence": compute_hit_confidence(
                    item,
                    query=response.query,
                    as_of=day,
                    temporal_mode=temporal_mode,
                    explicit_date=explicit_date,
                ),
                "temporal_note": _temporal(item.version, day),
            }
        )
        for item in response.results
    ]
    return response.model_copy(
        update={
            "confidence": None,
            "results": enriched,
            "coverage": _coverage(response.query, enriched, day, explicit_date),
        }
    )
