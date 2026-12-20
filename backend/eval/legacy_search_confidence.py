"""Offline A: scoring extract from services/search.py at 64cb371a6a4a71893037cd32f3e69862d390bc98.

Never imported by the serving path; pass a fixed as_of to replay hit scores.
"""

import math
from collections.abc import Sequence
from datetime import date

from app.db.base import business_today
from app.schemas.search import SearchConfidence, SearchConfidenceLevel, SearchResult


def _confidence_level(score: int) -> SearchConfidenceLevel:
    if score >= 80:
        return "high"
    if score >= 55:
        return "medium"
    return "low"


def _normalize_rerank_score(value: float) -> float:
    """将精排分数归一化到 [0, 1]：支持 [0, 1] 概率值与原始 logit。"""
    if 0.0 <= value <= 1.0:
        return value
    if value >= 40.0:
        return 1.0
    if value <= -40.0:
        return 0.0
    return 1.0 / (1.0 + math.exp(-value))


def compute_hit_confidence(
    result: SearchResult, *, as_of: date | None = None
) -> SearchConfidence:
    """基于多路召回印证、精排相关性与条文时效计算单条检索命中的 0-100 可信度评分。"""
    reasons: list[str] = []
    has_dense = result.dense_rank is not None
    has_keyword = result.keyword_rank is not None
    has_visual = result.visual_rank is not None
    has_graph = result.graph_rank is not None
    low_relevance = False
    effective_bonus = 10

    if result.rerank_score is not None:
        norm = _normalize_rerank_score(result.rerank_score)
        rank_text = (
            f"精排第 {result.rerank_rank} 位" if result.rerank_rank else "已精排复核"
        )
        if norm < 0.25:
            # 跨语言/口语查询在精排模型下原始分偏低（如 0.17~0.25），但语义与词面双路均居前列且相似度较高时给予中置信托底
            is_unanimous_colloquial = (
                norm >= 0.17
                and has_dense
                and has_keyword
                and result.dense_rank == 1
                and result.keyword_rank == 1
                and result.dense_score is not None
                and result.dense_score >= 0.62
            )
            is_cross_lingual_top = (
                norm >= 0.17
                and has_dense
                and has_keyword
                and result.dense_rank == 1
                and (result.keyword_rank or 99) <= 2
                and result.dense_score is not None
                and result.dense_score >= 0.68
            )
            if is_unanimous_colloquial or is_cross_lingual_top:
                low_relevance = True
                score = 56
                reasons.append(
                    f"精排原始分偏低（{rank_text}，可能受跨语言或口语表述影响），但语义与关键词双路均居前列"
                )
            else:
                low_relevance = True
                score = round(25 + norm * 80)
                reasons.append(f"精排相关性偏低（{rank_text}），与检索意图匹配度弱")
        else:
            score = round(35 + norm * 53)
            if norm >= 0.75:
                reasons.append(f"精排相关性高（{rank_text}）")
            elif norm >= 0.45:
                reasons.append(f"精排相关性中等（{rank_text}）")
            else:
                reasons.append(f"精排相关性偏低（{rank_text}），建议核对条文语境")
            if has_dense and has_keyword:
                score += 5
                reasons.append("语义与关键词双路召回印证")
    elif has_dense and has_keyword:
        best_rank = min(result.dense_rank, result.keyword_rank)  # type: ignore[type-var]
        if result.dense_score is not None and 0.0 <= result.dense_score <= 1.0:
            ds = result.dense_score
            if ds >= 0.75:
                score = 78 + (6 if best_rank <= 3 else 3 if best_rank <= 6 else 0)
                reasons.append(
                    f"语义（第 {result.dense_rank}）与关键词（第 {result.keyword_rank}）双路召回印证"
                )
            elif ds >= 0.68:
                score = 72 + (4 if best_rank <= 3 else 2 if best_rank <= 6 else 0)
                reasons.append(
                    f"语义（第 {result.dense_rank}）与关键词（第 {result.keyword_rank}）双路召回印证"
                )
            elif ds >= 0.63 and result.dense_rank == 1 and result.keyword_rank == 1:
                # 口语/简称精确命中：语义与关键词双双排名第 1 时平滑过渡，避免在 0.68 处断崖掉入 low
                score = round(58 + (ds - 0.63) / 0.05 * 8)
                effective_bonus = 6
                reasons.append(
                    f"语义（第 1）与关键词（第 1）双路首位印证（相似度 {ds:.2f}），建议核对口语简称语境"
                )
            elif ds >= 0.55:
                low_relevance = True
                score = round(38 + (ds - 0.55) / 0.13 * 16)
                reasons.append(
                    f"语义与关键词双路召回但语义相似度偏低（{ds:.2f}），建议谨慎核对条文语境"
                )
            else:
                low_relevance = True
                score = round(20 + ds * 32)
                reasons.append(f"语义相似度很低（{ds:.2f}），可能仅为局部词面巧合命中")
        else:
            score = 74 + (6 if best_rank <= 3 else 3 if best_rank <= 6 else 0)
            reasons.append(
                f"语义（第 {result.dense_rank}）与关键词（第 {result.keyword_rank}）双路召回印证"
            )
    elif has_dense:
        if result.dense_score is not None and 0.0 <= result.dense_score <= 1.0:
            ds = result.dense_score
            if ds >= 0.68:
                score = round(42 + ds * 38)
                if result.dense_rank is not None and result.dense_rank <= 3:
                    score += 4
                reasons.append(
                    f"仅语义通道命中（第 {result.dense_rank} 位），缺少关键词字面印证"
                )
            elif ds >= 0.55:
                low_relevance = True
                score = round(40 + (ds - 0.55) / 0.13 * 14)
                reasons.append(
                    f"仅语义通道弱命中（第 {result.dense_rank} 位，相似度 {ds:.2f}），缺少关键词印证"
                )
            else:
                low_relevance = True
                score = round(18 + ds * 40)
                reasons.append(
                    f"仅语义通道低相关命中（相似度 {ds:.2f}），缺少关键词字面印证"
                )
        else:
            score = 66 + (
                4 if result.dense_rank is not None and result.dense_rank <= 3 else 0
            )
            reasons.append(
                f"仅语义通道命中（第 {result.dense_rank} 位），缺少关键词字面印证"
            )
    elif has_keyword:
        rank = result.keyword_rank or 99
        low_relevance = True
        score = 52 if rank <= 3 else 46 if rank <= 8 else 40
        reasons.append(f"仅关键词字面命中（第 {rank} 位），未进入语义通道前列")
    elif has_visual:
        rank = result.visual_rank or 99
        score = 66 if rank <= 3 else 60
        reasons.append(f"视觉页面通道命中（第 {rank} 位）")
    elif has_graph:
        if result.retrieval_source == "graph_direct_citation":
            score = 64
            reasons.append("由知识图谱直接援引关系补入，建议结合主命中条文核对")
        else:
            score = 52
            reasons.append("由知识图谱关联扩展补入，相关性弱于直接命中条文")
    elif result.retrieval_source == "structural_neighbour":
        score = 42
        reasons.append("由同版本相邻条文补入，请核对适用范围")
    else:
        score = 55
        reasons.append("已命中已发布制度条文")

    today = as_of if as_of is not None else business_today()
    validity = result.version.validity_status
    is_future_effective = (
        result.version.effective_date is not None
        and result.version.effective_date > today
    )
    if validity == "not_yet_effective" or (
        is_future_effective and validity in ("unknown", "effective")
    ):
        score -= 8
        reasons.append("条文尚未生效（登记生效日晚于当前日期），请注意生效日期")
        score = min(score, 78)
    elif validity == "effective":
        if not low_relevance:
            score += effective_bonus
            reasons.append("条文已核验为现行有效")
        else:
            reasons.append("条文虽为现行有效，但与当前检索词相关性偏低")
    elif validity == "unknown":
        score -= 5
        reasons.append("条文时效状态尚未核验")
    elif validity == "amended":
        score -= 15
        reasons.append("条文已修订，建议核对最新版本")
        score = min(score, 74)
    elif validity == "repealed":
        score -= 25
        reasons.append("条文已废止，请注意时效风险")
        score = min(score, 69)

    clamped = max(0, min(100, score))
    return SearchConfidence(
        score=clamped,
        level=_confidence_level(clamped),
        reasons=reasons,
    )


def compute_search_confidence(results: Sequence[SearchResult]) -> SearchConfidence:
    """基于前列命中条文的相关性、多路印证与时效状态计算本次全文检索整体可信度。"""
    if not results:
        return SearchConfidence(
            score=0,
            level="low",
            reasons=["未在当前可见已发布制度中检索到匹配条文"],
        )

    scored = [
        item.confidence if item.confidence is not None else compute_hit_confidence(item)
        for item in results
    ]
    top_slice = list(results[:3])
    top_scores = [c.score for c in scored[:3]]
    top1 = top_scores[0]
    avg_top = sum(top_scores) / len(top_scores)
    score = round(0.6 * top1 + 0.4 * avg_top)
    first = top_slice[0]
    if (
        top1 >= 55
        and first.rerank_score is not None
        and first.dense_rank == 1
        and (first.keyword_rank or 99) <= 2
        and score < 55
    ):
        score = 55

    reasons: list[str] = []
    if first.rerank_score is not None:
        reasons.append("已通过 Cross-Encoder 精排复核")
    if first.dense_rank is not None and first.keyword_rank is not None:
        reasons.append("首位命中条文获语义与关键词双路印证")
    elif first.dense_rank is not None:
        reasons.append("首位命中条文来自语义通道召回")
    elif first.keyword_rank is not None:
        reasons.append("首位命中条文来自关键词字面匹配")
    elif first.visual_rank is not None:
        reasons.append("首位命中条文来自视觉页面召回")
    elif first.graph_rank is not None:
        reasons.append("首位结果由知识图谱关联补入，建议核对原文")

    high_count = sum(1 for item in scored if item.level == "high")
    if high_count >= 2:
        reasons.append(f"共 {high_count} 条高可信命中条文相互印证")

    statuses = {item.version.validity_status for item in top_slice}
    if statuses == {"effective"}:
        reasons.append(f"前 {len(top_slice)} 条结果均已核验为现行有效")
    elif "repealed" in statuses:
        reasons.append("前列结果包含已废止条文，请注意时效范围")
    elif "amended" in statuses:
        reasons.append("前列结果包含已修订条文，建议核对最新版本")
    else:
        reasons.append("前列结果包含尚未生效或时效待核验条文")

    clamped = max(0, min(100, score))
    return SearchConfidence(
        score=clamped,
        level=_confidence_level(clamped),
        reasons=reasons,
    )
