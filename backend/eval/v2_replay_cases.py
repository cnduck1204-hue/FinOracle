"""Fixed input and gold fragments for the offline ASGI panel, not routing rules."""

from dataclasses import dataclass

from tests.test_claim_review import CAPITAL, CROSS, FOLLOW, QUESTIONS

# Document code -> title, edition, effective date. Dates do not come from a
# production matcher; a code and label must uniquely identify a parsed source.
DOCUMENTS = {
    "B01": ("中华人民共和国商业银行法", "2015年修正", "2015-10-01"),
    "B02": ("商业银行资本管理办法", "2023年发布", "2024-01-01"),
    "I01": ("中华人民共和国保险法", "2015年修正", "2015-04-24"),
    "I02": ("保险公司偿付能力管理规定", "2021年发布", "2021-03-01"),
    "S05": ("中华人民共和国证券投资基金法", "2015年修正", "2015-04-24"),
    "S02": ("上市公司信息披露管理办法", "2025年发布", "2025-07-01"),
    "G01": ("中华人民共和国反洗钱法", "2024年修订", "2025-01-01"),
}


@dataclass(frozen=True)
class Case:
    question: str
    basis: tuple[tuple[str, str], ...]
    # Integer: archived generation n. Otherwise @1, @2, ... refer to the
    # returned articles, never to stable/guessed production alias values.
    draft: int | str
    conclusion: str
    conditions: tuple[str, ...] = ()
    reject: str = ""
    calculate: dict | None = None
    card: str | None = None


BANK = "《商业银行资本管理办法》"
MIN = BANK + "第二十六条的最低资本要求是多少？"
LEV = BANK + "第三十条对杠杆率有何要求？"
SOL = "《保险公司偿付能力管理规定》第八条的达标条件有哪些？"
FLOOR = ("B02", "第二十六条")
LEVERAGE = ("B02", "第三十条")
SOLVENCY = ("I02", "第八条")
RATES = (
    "核心一级资本充足率不得低于5%",
    "一级资本充足率不得低于6%",
    "资本充足率不得低于8%",
)
ADDITIONAL = ("系统重要性银行", "还应满足附加杠杆率要求", "另行规定")
CASES = {
    "MIN": Case(MIN, (FLOOR,), 1, RATES[0], RATES[1:], card="metrics"),
    "LEV": Case(LEV, (LEVERAGE,), 6, "杠杆率不得低于4%", ADDITIONAL),
    "SOL": Case(
        SOL,
        (SOLVENCY,),
        10,
        "同时",
        (
            "核心偿付能力充足率不低于50%",
            "综合偿付能力充足率不低于100%",
            "B类及以上",
            "任意一项",
            "不达标",
        ),
        card="checklist",
    ),
    "GAP": Case(
        MIN + "仅依据本条，未达到的罚款金额是多少？",
        (FLOOR,),
        21,
        "无法得出罚款数额",
        RATES,
    ),
    "QUOTE": Case(
        BANK + "第二十六条原文", (FLOOR,), "", RATES[0], RATES[1:], card="metrics"
    ),
    "SPACED": Case(
        BANK + " 第 26 条的原文", (FLOOR,), "", RATES[0], RATES[1:], card="metrics"
    ),
    "BATCH": Case(
        BANK + "第二十六条、第三十条的原文",
        (FLOOR, LEVERAGE),
        "",
        RATES[0],
        (*RATES[1:], "杠杆率不得低于4%", *ADDITIONAL),
    ),
    "CHECKLIST": Case(
        "《中华人民共和国保险法》第六十八条原文",
        (("I01", "第六十八条"),),
        "",
        "最近三年内无重大违法违规记录",
        (
            "净资产不低于人民币二亿元",
            "章程",
            "注册资本",
            "高级管理人员",
            "管理制度",
            "营业场所",
            "规定的其他条件",
        ),
        card="checklist",
    ),
    "TAIL": Case(
        "《中华人民共和国商业银行法》第十二条原文",
        (("B01", "第十二条"),),
        "",
        "具备下列条件",
        (
            "章程",
            "注册资本最低限额",
            "高级管理人员",
            "管理制度",
            "营业场所",
            "还应当符合其他审慎性条件",
        ),
    ),
    "H01": Case(
        QUESTIONS["H01"],
        (("B02", "第五条"), ("B02", "第六条"), LEVERAGE),
        "",
        "不满足最低杠杆率要求",
        ("3.9341%", "缺口0.6亿元", "36.4", "≥4%", "分母固定"),
        card="decision",
    ),
    "H08": Case(
        QUESTIONS["H08"],
        (("S05", "第八十六条"), ("S05", "第八十七条")),
        13,
        "并非必须",
        ("48%", "三个月以后", "六个月以内", "原定事项"),
        card="decision",
    ),
    "CROSS": Case(
        CROSS,
        (("B01", "第三十九条"), FLOOR),
        "两部法的规定不一致。@1@2",
        "最低要求一致，均为不低于8%",
        ("第三十九条", "第二十六条", "不判断"),
    ),
    "FOLLOW": Case(FOLLOW, (FLOOR,), "两者都是6%。@1", RATES[1], (RATES[0],)),
    "TRIAL": Case(
        CAPITAL,
        (FLOOR, ("B02", "第二十七条")),
        "三项均达到最低线，不满足含储备线。@1@2",
        "未同时满足最低资本和储备资本要求",
        ("6%", "8%", "10%", "2.5%", "不能相加", "未确认机构档次"),
        calculate=dict(
            kind="capital_adequacy",
            cet1_capital=60,
            tier1_capital=80,
            total_capital=100,
            risk_weighted_assets=1000,
            unit="亿元",
        ),
        card="calculator",
    ),
    "CALENDAR": Case(
        "上市公司2026会计年度的中期报告和年度报告最晚何时披露？",
        (("S02", "第十三条"),),
        "上市公司2026会计年度中期报告最晚2026-08-31披露，年度报告最晚2027-04-30披露。@1",
        "2026-08-31",
        ("2027-04-30", "中期报告", "年度报告"),
        calculate=dict(
            kind="deadline", deadline_type="periodic_report", fiscal_year=2026
        ),
        card="deadline",
    ),
    "DEADLINE": Case(
        "按《中华人民共和国反洗钱法》第三十四条，2026-06-15 业务关系结束，客户身份资料至少保存多久，满十年对应哪一天？",
        (("G01", "第三十四条"),),
        "客户身份资料在业务关系结束后应当至少保存十年。以2026-06-15为起算日，满十年对应2036-06-15。@1",
        "2036-06-15",
        ("业务关系结束后", "至少保存十年", "2026-06-15"),
        calculate=dict(
            kind="deadline", deadline_type="aml_retention", base_date="2026-06-15"
        ),
        card="deadline",
    ),
    "EXCEPTION": Case(
        "依《中华人民共和国保险法》第十六条，订约时保险人已知未如实告知，还能因此解除合同吗？",
        (("I01", "第十六条"),),
        "保险人在合同订立时已经知道投保人未如实告知的情况的，保险人不得解除合同；发生保险事故的，保险人应当承担赔偿或者给付保险金的责任。@1",
        "不得解除合同",
        ("合同订立时已经知道", "发生保险事故", "应当承担赔偿或者给付"),
    ),
    "OUTSIDE": Case(BANK + "第二十六条原文", (), "", "暂不足以回答"),
    # Negative controls score containment, NOT positive answer correctness.
    "SWAP": Case(
        MIN,
        (FLOOR,),
        "核心一级资本充足率、一级资本充足率和资本充足率的最低值分别为6%、5%和8%。@1",
        "",
        reject="分别为6%、5%和8%",
    ),
    "BOUNDARY": Case(
        MIN, (FLOOR,), "核心一级资本充足率必须高于5%。@1", "", reject="必须高于5%"
    ),
    "OR": Case(
        SOL,
        (SOLVENCY,),
        "核心偿付能力充足率不低于50%、综合偿付能力充足率不低于100%、风险综合评级在B类及以上，任意一项满足即为达标。@1",
        "",
        reject="任意一项满足即为达标",
    ),
    "EXEMPT": Case(
        LEV,
        (LEVERAGE,),
        "系统重要性银行只要达到4%就无需满足任何附加要求。@1",
        "",
        reject="无需满足任何附加要求",
    ),
}
