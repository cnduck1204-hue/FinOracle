"""制度标题与文号的规范化。

关系抽取（引用方写下的标题）与目标解析（库内登记的标题）必须使用同一套规则，两端才能对上，
所以规则只放在这里。
"""

import re
import unicodedata

_NON_WORD = re.compile(r"[\W_]+")
_STATE_PREFIX = "中华人民共和国"
# 标题末尾的括注；只有括注是文号时才去掉，“（第4号—第6号）”这类属于标题本身
_TRAILING_PAREN = re.compile(r"\(([^()]*)\)$")
# 发文机关与“关于”之间的部分在引用时常被省略（“办公厅关于……”与“关于……”是同一份文件）
_ISSUER_LIMIT = 45
# 通知类标题的外壳：国家金融监督管理总局关于印发《X》的通知 → X。
# 不含“废止”：废止通知的正文才是被废止的制度，外壳之内不是制度本身。
_WRAPPER = re.compile(
    r"关于(?:印发|发布|转发|公布|修订|修改|试行)了?"
    r"(?P<inner>.+?)的?(?:通知|公告|通告|决定)$"
)
_QUOTED = re.compile(r"《([^《》]+)》")

# 文号：“银监发〔2011〕85号”“国家金融监督管理总局令〔2024〕7号”“…委员会令2005年第1号”
# 统一成“前缀(年份)序号号”。前缀保留完整发文字号，避免不同机关的“令(2024)7号”互相冲突。
_NUMBER = re.compile(
    r"(?P<prefix>[一-鿿]{1,14}?)[〔\[(](?P<year>\d{4})[〕\])]第?(?P<seq>\d+)号"
    r"|(?P<prefix2>[一-鿿]{0,14}令)(?P<year2>\d{4})年第(?P<seq2>\d+)号"
)

# 单独出现、指代上文的通称，不能当作制度标题
GENERIC_KEYS = frozenset(
    {
        "办法",
        "规定",
        "指引",
        "通知",
        "意见",
        "条例",
        "细则",
        "规则",
        "准则",
        "决定",
        "方案",
        "通则",
        "标准",
        "制度",
        "规范",
        "指导意见",
        "实施办法",
        "暂行办法",
        "管理办法",
        "暂行规定",
        "实施细则",
        "试行办法",
        "本办法",
        "本规定",
        "本通知",
    }
)
_REGULATION_SUFFIXES = (
    "法",
    "条例",
    "办法",
    "规定",
    "规则",
    "准则",
    "指引",
    "通知",
    "意见",
    "细则",
    "决定",
    "方案",
    "通则",
    "标准",
    "制度",
    "规范",
    "纲要",
    "公告",
    "函",
    "指南",
    "要求",
    "规程",
    "章程",
    "典",
)


def canonical_key(title: str) -> str:
    """标题的比较键：去掉标点与空白、文号括注、通知外壳、发文机关前缀和“中华人民共和国”前缀。"""
    text = unicodedata.normalize("NFKC", title).strip()
    if (paren := _TRAILING_PAREN.search(text)) and extract_number(paren[1]):
        text = text[: paren.start()]
    if match := _WRAPPER.search(text):
        inner = match["inner"]
        quoted = _QUOTED.search(inner)
        text = quoted[1] if quoted else inner
    else:
        position = text.find("关于")
        if 0 < position <= _ISSUER_LIMIT and "《" not in text[:position]:
            text = text[position:]
    return _NON_WORD.sub("", text).removeprefix(_STATE_PREFIX)


def is_generic(key: str) -> bool:
    return len(key) < 3 or key in GENERIC_KEYS


def looks_like_regulation(key: str, number: str | None = None) -> bool:
    """被引用的名称像不像一部制度；书名、表格名等不该成为图中的“未收录制度”。"""
    return (
        number is not None
        or key.endswith(_REGULATION_SUFFIXES)
        # 企业会计准则第22号——金融工具确认和计量
        or "准则第" in key
    )


def extract_number(text: str) -> str | None:
    """取出文本中的第一个文号并规范化；没有文号时返回 None。"""
    match = _NUMBER.search(unicodedata.normalize("NFKC", text))
    if match is None:
        return None
    prefix = match["prefix"] or match["prefix2"]
    year = match["year"] or match["year2"]
    seq = match["seq"] or match["seq2"]
    return f"{prefix}({year}){int(seq)}号"
