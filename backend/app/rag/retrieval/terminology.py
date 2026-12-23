"""Generic financial terminology normalization and query expansion.

Bridges everyday/industry abbreviations and colloquial phrasing to formal
Chinese regulatory terminology during retrieval ONLY. Never maps individual
test questions to specific regulations, articles, or chunk IDs.
"""

import re
import unicodedata

# (pattern, formal regulatory terms to append as query expansion)
# Keep entries strictly domain-general financial vocabulary.
_TERM_SYNONYMS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("券商", ("证券公司",)),
    ("投行", ("证券公司", "保荐机构")),
    ("保本承诺", ("收益", "赔偿损失", "作出承诺")),
    ("稳赚不赔", ("收益", "赔偿", "损失", "作出承诺")),
    ("保本保息", ("保证本金", "承诺收益")),
    ("刚性兑付", ("承诺收益", "保本", "垫付")),
    ("承诺保本", ("收益", "赔偿损失", "作出承诺")),
    ("央行", ("中国人民银行",)),
    ("金监总局", ("国家金融监督管理总局",)),
    ("银保监", ("国家金融监督管理总局",)),
    ("财险", ("财产保险",)),
    ("寿险", ("人身保险", "人寿保险")),
    ("车险", ("机动车辆保险", "财产保险")),
    ("独董", ("独立董事",)),
    ("董秘", ("董事会秘书",)),
    ("信披", ("信息披露",)),
    ("消保", ("消费者权益保护",)),
    ("资管", ("资产管理",)),
    ("代销", ("代理销售",)),
    ("公募", ("公开募集",)),
    ("私募", ("非公开募集",)),
    ("高管", ("高级管理人员",)),
    ("实控人", ("实际控制人",)),
    ("内幕炒股", ("内幕交易",)),
    ("坐庄", ("操纵证券市场",)),
    ("老鼠仓", ("利用未公开信息交易",)),
    ("黑嘴", ("虚假", "误导性陈述", "证券投资咨询")),
    ("飞单", ("私自销售", "非本机构", "代理销售")),
    ("抽屉协议", ("未披露", "隐瞒", "关联交易")),
    ("贴息揽储", ("吸收存款", "违规返利")),
    ("暴力催收", ("催收", "骚扰", "合法权益")),
    ("杀熟", ("差别待遇", "公平交易")),
    ("误导销售", ("误导性陈述", "欺骗", "隐瞒重要情况")),
    ("捆绑销售", ("强制搭售", "附加不合理条件")),
    ("搭售", ("强制搭售", "附加不合理条件")),
    ("霸王条款", ("格式条款", "免除自身责任", "加重对方责任")),
    ("洗钱", ("反洗钱", "可疑交易")),
    ("尽调", ("尽职调查",)),
    ("授信集中度", ("同一借款人", "单一借款人", "贷款余额", "资本余额")),
    ("单一借款人", ("同一借款人", "贷款余额", "资本余额")),
    ("不良贷款", ("关注类", "次级类", "可疑类", "损失类")),
    ("破产清算", ("进入破产清算程序", "损失类")),
    ("双录", ("录音录像", "可回溯")),
    ("冷静期", ("犹豫期", "撤单")),
    ("两年不可抗辩", ("解除合同", "二年", "如实告知")),
    ("不可抗辩", ("解除合同", "二年", "如实告知")),
    ("减持套现", ("股东减持", "减持股份")),
    ("违规减持", ("减持股份", "限制转让期限")),
    ("窗口期", ("敏感期", "定期报告")),
    ("资本缓冲", ("储备资本", "逆周期资本")),
    ("分红", ("分配利润", "现金股利")),
    ("炒信", ("严重失信主体名单",)),
    ("黑名单", ("严重失信主体名单",)),
    ("老赖", ("失信", "严重失信主体名单")),
    ("牌照", ("许可证", "行政许可")),
    ("罚没", ("没收违法所得", "罚款")),
    ("脱实向虚", ("服务实体经济",)),
    ("影子银行", ("多层嵌套", "通道业务")),
    ("穿透识别", ("穿透", "实际控制人", "受益所有人")),
    ("利益输送", ("关联交易", "不正当利益")),
    ("抢跑", ("内幕交易", "利用未公开信息")),
)

_MAX_EXPANSION_TERMS = 8


def expand_financial_query(query: str) -> str | None:
    """Return an expanded query string if domain synonyms apply, else None.

    Preserves the original query text intact and appends unique formal terms.
    Returns None for queries that contain explicit article locators or no matches.
    """
    normalized = unicodedata.normalize("NFKC", query).strip()
    if not normalized or len(normalized) > 200:
        return None
    if re.search(r"《[^《》]+》|第[0-9零〇一二两三四五六七八九十百千]+条", normalized):
        return None

    additions: list[str] = []
    seen = set()
    for trigger, replacements in _TERM_SYNONYMS:
        if trigger in normalized:
            for term in replacements:
                if term not in normalized and term not in seen:
                    seen.add(term)
                    additions.append(term)
                    if len(additions) >= _MAX_EXPANSION_TERMS:
                        break
        if len(additions) >= _MAX_EXPANSION_TERMS:
            break

    if not additions:
        return None
    return f"{normalized} {' '.join(additions)}"


def fuse_query_hits(
    primary_hits: list,
    expanded_hits: list,
    *,
    limit: int,
    k: int = 60,
    expansion_weight: float = 0.92,
) -> list:
    """Reciprocal-rank fuse original and synonym-expanded hit lists.

    Original hits keep their rank/score metadata when present in both lists.
    """
    if not expanded_hits:
        return primary_hits[:limit]
    if not primary_hits:
        return expanded_hits[:limit]

    from dataclasses import replace

    scores: dict[int, float] = {}
    chosen: dict[int, object] = {}
    for rank, hit in enumerate(primary_hits, start=1):
        scores[hit.chunk_id] = scores.get(hit.chunk_id, 0.0) + 1.0 / (k + rank)
        chosen[hit.chunk_id] = hit
    for rank, hit in enumerate(expanded_hits, start=1):
        scores[hit.chunk_id] = scores.get(hit.chunk_id, 0.0) + expansion_weight / (
            k + rank
        )
        if hit.chunk_id not in chosen:
            chosen[hit.chunk_id] = replace(
                hit, retrieval_source="terminology_expansion"
            )

    fused = [replace(chosen[cid], score=score) for cid, score in scores.items()]
    fused.sort(key=lambda item: (-item.score, item.chunk_id))
    return fused[:limit]
