"""Compute full retrieval and QA metrics, Wilson 95% CIs, CSV exports, and summary JSON.

Usage:
  cd backend
  .venv/bin/python eval/audit_20261223/compute_metrics.py --stage retrieval
  .venv/bin/python eval/audit_20261223/compute_metrics.py --stage all
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import statistics
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

EVAL_DIR = Path(__file__).resolve().parent
PIPELINES = ("structured-hybrid", "graph-hybrid", "graph-hybrid-rerank")


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    idx = (len(ordered) - 1) * p
    lo = int(idx)
    hi = min(lo + 1, len(ordered) - 1)
    frac = idx - lo
    return round(ordered[lo] * (1 - frac) + ordered[hi] * frac, 2)


def latency_stats(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"count": 0, "mean": None, "p50": None, "p95": None, "p99": None, "min": None, "max": None}
    return {
        "count": len(values),
        "mean": round(statistics.mean(values), 2),
        "p50": percentile(values, 0.50),
        "p95": percentile(values, 0.95),
        "p99": percentile(values, 0.99),
        "min": round(min(values), 2),
        "max": round(max(values), 2),
    }


def wilson_ci(k: int, n: int, z: float = 1.959963984540054) -> dict[str, float] | None:
    if n <= 0:
        return None
    p = k / n
    denom = 1 + (z * z) / n
    center = (p + (z * z) / (2 * n)) / denom
    half = (z * math.sqrt((p * (1 - p) + (z * z) / (4 * n)) / n)) / denom
    return {
        "p": round(p, 4),
        "low": round(max(0.0, center - half), 4),
        "high": round(min(1.0, center + half), 4),
    }


def ndcg_at_k(relevances: list[int], ideal_relevances: list[int], k: int = 10) -> float:
    def dcg(vals: list[int]) -> float:
        return sum((2**r - 1) / math.log2(i + 2) for i, r in enumerate(vals[:k]) if r > 0)

    idcg = dcg(sorted(ideal_relevances, reverse=True))
    if idcg <= 0:
        return 0.0
    return dcg(relevances) / idcg


def eval_single_retrieval(gt: dict[str, Any], rec: dict[str, Any]) -> dict[str, Any]:
    results = rec.get("results") or []
    rel_grades: dict[int, int] = {int(k): int(v) for k, v in (gt.get("relevant_grades") or {}).items()}
    rel_ids = set(rel_grades.keys())
    target_doc_titles = {td["document_title"] for td in (gt.get("target_documents") or [])}
    forb_docs = set(gt.get("forbidden_documents") or [])
    forb_vs = set(gt.get("forbidden_validity_statuses") or [])

    hit_cids = [r["chunk_id"] for r in results]
    rels_in_order = [rel_grades.get(cid, 0) for cid in hit_cids]

    out: dict[str, Any] = {
        "question_id": gt["question_id"],
        "category": gt["category"],
        "difficulty": gt["difficulty"],
        "expected_behavior": gt["expected_behavior"],
        "success": bool(rec.get("success")),
        "result_count": len(results),
        "client_latency_ms": rec.get("client_latency_ms"),
        "server_timing": rec.get("server_timing"),
        "top1_conf_score": (results[0].get("confidence") or {}).get("score") if results else None,
        "top1_conf_level": (results[0].get("confidence") or {}).get("level") if results else None,
        "max_conf_score": max(
            ((r.get("confidence") or {}).get("score") or 0) for r in results
        ) if results else 0,
        "forbidden_doc_hit": any(r.get("document_title") in forb_docs for r in results),
        "forbidden_vs_hit": any(r.get("validity_status") in forb_vs for r in results),
    }

    if rel_ids:
        for k in (1, 3, 5, 10):
            top_cids = set(hit_cids[:k])
            out[f"hit@{k}"] = 1.0 if (top_cids & rel_ids) else 0.0
            out[f"doc_hit@{k}"] = 1.0 if any(r.get("document_title") in target_doc_titles for r in results[:k]) else 0.0
            if k in (5, 10):
                out[f"recall@{k}"] = len(top_cids & rel_ids) / len(rel_ids)
                out[f"doc_recall@{k}"] = (
                    len({r.get("document_title") for r in results[:k]} & target_doc_titles) / len(target_doc_titles)
                    if target_doc_titles else 0.0
                )
        out["precision@5"] = len(set(hit_cids[:5]) & rel_ids) / 5.0
        rr = 0.0
        for rank, cid in enumerate(hit_cids[:10], start=1):
            if cid in rel_ids:
                rr = 1.0 / rank
                break
        out["mrr@10"] = rr
        out["ndcg@10"] = ndcg_at_k(rels_in_order, list(rel_grades.values()), 10)
    else:
        for k in (1, 3, 5, 10):
            out[f"hit@{k}"] = None
            out[f"doc_hit@{k}"] = None
        out["recall@5"] = None
        out["recall@10"] = None
        out["doc_recall@5"] = None
        out["doc_recall@10"] = None
        out["precision@5"] = None
        out["mrr@10"] = None
        out["ndcg@10"] = None

    # Temporal pass check
    if gt["category"] == "temporal":
        beh = gt["expected_behavior"]
        if beh == "filter_repealed":
            passed = (not out["forbidden_doc_hit"]) and (not out["forbidden_vs_hit"]) and (out["hit@10"] == 1.0)
        elif beh == "filter_not_yet_effective":
            passed = not out["forbidden_doc_hit"]
        elif beh in ("include_repealed", "historical_as_of", "retrieve_target"):
            passed = out["hit@10"] == 1.0
        elif beh == "retrieve_upcoming":
            all_future = all(
                (r.get("effective_date") or "") > gt["as_of"] or r.get("validity_status") == "not_yet_effective"
                for r in results
            )
            passed = (out["hit@10"] == 1.0) and all_future
        else:
            passed = False
        out["temporal_pass"] = passed
    else:
        out["temporal_pass"] = None

    # OOS recognition check
    if gt["category"] == "out_of_scope":
        out["oos_not_high"] = (len(results) == 0) or (out["top1_conf_level"] != "high")
        out["oos_is_low"] = (len(results) == 0) or (out["top1_conf_level"] == "low")
    else:
        out["oos_not_high"] = None
        out["oos_is_low"] = None

    return out


def mean_or_none(vals: list[float | None]) -> float | None:
    clean = [v for v in vals if v is not None]
    return round(statistics.mean(clean), 4) if clean else None


def compute_retrieval_summary() -> dict[str, Any]:
    gt_items = load_jsonl(EVAL_DIR / "retrieval_eval_set.jsonl")
    gt_by_id = {x["question_id"]: x for x in gt_items}
    raw_rows = load_jsonl(EVAL_DIR / "retrieval_raw_results.jsonl")

    by_pipe: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in raw_rows:
        by_pipe[r["pipeline"]].append(r)

    summary: dict[str, Any] = {
        "formula_definitions": {
            "normal_scope_rule": "Questions with non-empty relevant_chunk_ids excluding out_of_scope (5) and filter_not_yet_effective (2: RET-080, RET-081).",
            "Hit@K": "(1/N_normal) * sum_q I(|TopK(q) ∩ Rel(q)| >= 1), strict chunk_id match.",
            "Precision@5": "(1/N_normal) * sum_q |Top5(q) ∩ Rel(q)| / 5.",
            "Recall@K": "(1/N_normal) * sum_q |TopK(q) ∩ Rel(q)| / |Rel(q)|.",
            "MRR@10": "(1/N_normal) * sum_q (1 / rank_first_rel_in_top10(q), or 0).",
            "NDCG@10": "(1/N_normal) * sum_q DCG@10(q) / IDCG@10(q), gain = 2^grade - 1, discount = log2(rank + 1), grade ∈ {0,1,2,3}.",
            "Temporal_Filter_Accuracy": "Fraction of 10 temporal queries meeting exact expected_behavior (filter/include/upcoming/as_of) with zero forbidden leaks.",
            "OOS_Recognition_Accuracy": "Fraction of 5 out_of_scope queries where result set is empty OR top1.confidence.level != 'high' (also reports strict '== low').",
            "Request_Success_Rate": "Fraction of 100 queries returning HTTP 200 without error.",
        },
        "pipelines": {},
        "deltas": {},
        "recommendation": {},
    }

    for pipe in PIPELINES:
        recs = by_pipe.get(pipe, [])
        evals = [eval_single_retrieval(gt_by_id[r["question_id"]], r) for r in recs if r["question_id"] in gt_by_id]
        normal = [e for e in evals if e["category"] != "out_of_scope" and e["hit@10"] is not None]
        temporal = [e for e in evals if e["category"] == "temporal"]
        must_exclude = [e for e in temporal if e["expected_behavior"] in ("filter_repealed", "filter_not_yet_effective")]
        oos = [e for e in evals if e["category"] == "out_of_scope"]

        client_lats = [e["client_latency_ms"] for e in evals if e["client_latency_ms"] is not None]
        cold_lats = [e["client_latency_ms"] for e in evals if e["client_latency_ms"] is not None and e["server_timing"] and not e["server_timing"]["embed_cache"]]
        warm_lats = [e["client_latency_ms"] for e in evals if e["client_latency_ms"] is not None and e["server_timing"] and e["server_timing"]["embed_cache"]]
        srv_lats = [e["server_timing"]["server_total_ms"] for e in evals if e["server_timing"]]
        stage_means = {}
        for fld in ("embed_ms", "dense_ms", "keyword_ms", "graph_expand_ms", "rerank_ms", "retrieval_ms"):
            vals = [e["server_timing"][fld] for e in evals if e["server_timing"]]
            stage_means[fld] = round(statistics.mean(vals), 2) if vals else None
        cold_embed_vals = [e["server_timing"]["embed_ms"] for e in evals if e["server_timing"] and not e["server_timing"]["embed_cache"]]
        stage_means["cold_embed_ms_mean"] = round(statistics.mean(cold_embed_vals), 2) if cold_embed_vals else None

        cache_hits = sum(1 for e in evals if e["server_timing"] and e["server_timing"]["cache_hit"])
        embed_cache_hits = sum(1 for e in evals if e["server_timing"] and e["server_timing"]["embed_cache"])

        # Per category breakdown
        by_cat: dict[str, Any] = {}
        for cat in sorted({e["category"] for e in evals}):
            ce = [e for e in evals if e["category"] == cat]
            cn = [e for e in ce if e["hit@10"] is not None]
            by_cat[cat] = {
                "count": len(ce),
                "normal_count": len(cn),
                "hit@1": mean_or_none([e["hit@1"] for e in cn]),
                "hit@3": mean_or_none([e["hit@3"] for e in cn]),
                "hit@5": mean_or_none([e["hit@5"] for e in cn]),
                "hit@10": mean_or_none([e["hit@10"] for e in cn]),
                "doc_hit@5": mean_or_none([e["doc_hit@5"] for e in cn]),
                "precision@5": mean_or_none([e["precision@5"] for e in cn]),
                "recall@5": mean_or_none([e["recall@5"] for e in cn]),
                "recall@10": mean_or_none([e["recall@10"] for e in cn]),
                "mrr@10": mean_or_none([e["mrr@10"] for e in cn]),
                "ndcg@10": mean_or_none([e["ndcg@10"] for e in cn]),
                "latency_mean_ms": round(statistics.mean([e["client_latency_ms"] for e in ce if e["client_latency_ms"] is not None]), 2) if ce else None,
            }

        # Per difficulty breakdown (normal items)
        by_diff: dict[str, Any] = {}
        for diff in ("easy", "medium", "hard"):
            dn = [e for e in normal if e["difficulty"] == diff]
            by_diff[diff] = {
                "normal_count": len(dn),
                "hit@5": mean_or_none([e["hit@5"] for e in dn]),
                "hit@10": mean_or_none([e["hit@10"] for e in dn]),
                "recall@10": mean_or_none([e["recall@10"] for e in dn]),
                "mrr@10": mean_or_none([e["mrr@10"] for e in dn]),
                "ndcg@10": mean_or_none([e["ndcg@10"] for e in dn]),
            }

        temp_pass_cnt = sum(1 for e in temporal if e["temporal_pass"])
        temp_zero_leak_cnt = sum(1 for e in must_exclude if not e["forbidden_doc_hit"] and not e["forbidden_vs_hit"])
        oos_not_high_cnt = sum(1 for e in oos if e["oos_not_high"])
        oos_low_cnt = sum(1 for e in oos if e["oos_is_low"])
        ok_cnt = sum(1 for e in evals if e["success"])
        hit5_cnt = sum(1 for e in normal if e["hit@5"] == 1.0)

        summary["pipelines"][pipe] = {
            "total_queries": len(evals),
            "normal_denominator": len(normal),
            "temporal_denominator": len(temporal),
            "oos_denominator": len(oos),
            "request_success_rate": round(ok_cnt / len(evals), 4) if evals else None,
            "hit@1": mean_or_none([e["hit@1"] for e in normal]),
            "hit@3": mean_or_none([e["hit@3"] for e in normal]),
            "hit@5": mean_or_none([e["hit@5"] for e in normal]),
            "hit@5_ci95": wilson_ci(hit5_cnt, len(normal)),
            "hit@10": mean_or_none([e["hit@10"] for e in normal]),
            "doc_hit@1": mean_or_none([e["doc_hit@1"] for e in normal]),
            "doc_hit@5": mean_or_none([e["doc_hit@5"] for e in normal]),
            "doc_hit@10": mean_or_none([e["doc_hit@10"] for e in normal]),
            "precision@5": mean_or_none([e["precision@5"] for e in normal]),
            "recall@5": mean_or_none([e["recall@5"] for e in normal]),
            "recall@10": mean_or_none([e["recall@10"] for e in normal]),
            "doc_recall@10": mean_or_none([e["doc_recall@10"] for e in normal]),
            "mrr@10": mean_or_none([e["mrr@10"] for e in normal]),
            "ndcg@10": mean_or_none([e["ndcg@10"] for e in normal]),
            "temporal_filter_accuracy": round(temp_pass_cnt / len(temporal), 4) if temporal else None,
            "temporal_pass_count": temp_pass_cnt,
            "temporal_hard_isolation_rate": round(temp_zero_leak_cnt / len(must_exclude), 4) if must_exclude else None,
            "temporal_hard_isolation_count": temp_zero_leak_cnt,
            "temporal_hard_isolation_denom": len(must_exclude),
            "oos_recognition_not_high_rate": round(oos_not_high_cnt / len(oos), 4) if oos else None,
            "oos_recognition_not_high_count": oos_not_high_cnt,
            "oos_recognition_low_rate": round(oos_low_cnt / len(oos), 4) if oos else None,
            "oos_recognition_low_count": oos_low_cnt,
            "oos_top1_conf_scores": [e["top1_conf_score"] for e in oos],
            "oos_top1_conf_levels": [e["top1_conf_level"] for e in oos],
            "in_scope_top1_conf_mean": round(statistics.mean([e["top1_conf_score"] for e in normal if e["top1_conf_score"] is not None]), 2) if normal else None,
            "oos_top1_conf_mean": round(statistics.mean([e["top1_conf_score"] for e in oos if e["top1_conf_score"] is not None]), 2) if oos else None,
            "cache_hits": cache_hits,
            "embed_cache_hits": embed_cache_hits,
            "client_latency_ms": latency_stats(client_lats),
            "client_latency_cold_embed_ms": latency_stats(cold_lats),
            "client_latency_warm_embed_ms": latency_stats(warm_lats),
            "server_latency_ms": latency_stats(srv_lats),
            "server_stage_means_ms": stage_means,
            "by_category": by_cat,
            "by_difficulty": by_diff,
            "internal_targets": {
                "hit@5_ge_95pct": (mean_or_none([e["hit@5"] for e in normal]) or 0) >= 0.95,
                "mrr@10_ge_0.85": (mean_or_none([e["mrr@10"] for e in normal]) or 0) >= 0.85,
            },
            "per_question": evals,
        }

    # Ablation deltas
    def delta_block(p_new: str, p_base: str) -> dict[str, Any]:
        a = summary["pipelines"][p_base]
        b = summary["pipelines"][p_new]
        keys = ["hit@1", "hit@3", "hit@5", "hit@10", "precision@5", "recall@5", "recall@10", "mrr@10", "ndcg@10", "temporal_filter_accuracy", "oos_recognition_low_rate"]
        out = {k: round((b[k] or 0) - (a[k] or 0), 4) for k in keys}
        out["client_latency_mean_delta_ms"] = round((b["client_latency_ms"]["mean"] or 0) - (a["client_latency_ms"]["mean"] or 0), 2)
        out["client_latency_p50_delta_ms"] = round((b["client_latency_ms"]["p50"] or 0) - (a["client_latency_ms"]["p50"] or 0), 2)
        out["client_latency_p95_delta_ms"] = round((b["client_latency_ms"]["p95"] or 0) - (a["client_latency_ms"]["p95"] or 0), 2)
        out["cold_embed_mean_delta_ms"] = round((b["client_latency_cold_embed_ms"]["mean"] or 0) - (a["client_latency_cold_embed_ms"]["mean"] or 0), 2)
        out["cross_reg_recall@10_delta"] = round(
            (b["by_category"]["cross_regulation"]["recall@10"] or 0)
            - (a["by_category"]["cross_regulation"]["recall@10"] or 0),
            4,
        )
        out["cross_reg_hit@5_delta"] = round(
            (b["by_category"]["cross_regulation"]["hit@5"] or 0)
            - (a["by_category"]["cross_regulation"]["hit@5"] or 0),
            4,
        )
        return out

    if all(p in summary["pipelines"] and summary["pipelines"][p]["total_queries"] > 0 for p in PIPELINES):
        summary["deltas"]["graph_over_structured (B-A)"] = delta_block("graph-hybrid", "structured-hybrid")
        summary["deltas"]["rerank_over_graph (C-B)"] = delta_block("graph-hybrid-rerank", "graph-hybrid")
        summary["deltas"]["graph_rerank_over_structured (C-A)"] = delta_block("graph-hybrid-rerank", "structured-hybrid")

    # Write retrieval_metrics.csv
    csv_path = EVAL_DIR / "retrieval_metrics.csv"
    cols = [
        "pipeline", "total_queries", "normal_denominator", "request_success_rate",
        "hit@1", "hit@3", "hit@5", "hit@10", "doc_hit@5", "precision@5",
        "recall@5", "recall@10", "mrr@10", "ndcg@10",
        "temporal_filter_accuracy", "temporal_hard_isolation_rate",
        "oos_recognition_not_high_rate", "oos_recognition_low_rate",
        "client_mean_ms", "client_p50_ms", "client_p95_ms", "client_p99_ms",
        "cold_mean_ms", "warm_mean_ms", "embed_cache_hits", "cache_hits",
    ]
    with csv_path.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(cols)
        for pipe in PIPELINES:
            p = summary["pipelines"][pipe]
            w.writerow([
                pipe, p["total_queries"], p["normal_denominator"], p["request_success_rate"],
                p["hit@1"], p["hit@3"], p["hit@5"], p["hit@10"], p["doc_hit@5"], p["precision@5"],
                p["recall@5"], p["recall@10"], p["mrr@10"], p["ndcg@10"],
                p["temporal_filter_accuracy"], p["temporal_hard_isolation_rate"],
                p["oos_recognition_not_high_rate"], p["oos_recognition_low_rate"],
                p["client_latency_ms"]["mean"], p["client_latency_ms"]["p50"],
                p["client_latency_ms"]["p95"], p["client_latency_ms"]["p99"],
                p["client_latency_cold_embed_ms"]["mean"], p["client_latency_warm_embed_ms"]["mean"],
                p["embed_cache_hits"], p["cache_hits"],
            ])

    return summary


def compute_qa_summary() -> dict[str, Any]:
    qa_gt = {x["question_id"]: x for x in load_jsonl(EVAL_DIR / "qa_eval_set.jsonl")}
    qa_raw = {x["question_id"]: x for x in load_jsonl(EVAL_DIR / "qa_raw_results.jsonl")}
    judge_final = load_jsonl(EVAL_DIR / "judge_final.jsonl")
    if not judge_final:
        return {"status": "judge_final.jsonl not yet generated"}

    judge_by_id = {x["question_id"]: x for x in judge_final}
    rows: list[dict[str, Any]] = []
    for qid, j in sorted(judge_by_id.items()):
        gt = qa_gt[qid]
        raw = qa_raw[qid]
        rows.append({
            "question_id": qid,
            "category": gt["category"],
            "difficulty": gt["difficulty"],
            "expected_behavior": gt["expected_behavior"],
            "scores": j["scores"],
            "total_score": j["total_score"],
            "is_correct": bool(j["is_correct"]),
            "veto_triggered": bool(j["veto_triggered"]),
            "veto_reasons": j.get("veto_reasons") or [],
            "error_categories": j.get("error_categories") or [],
            "required_points_covered": j.get("required_points_covered"),
            "required_points_total": j.get("required_points_total"),
            "citation_accurate": j.get("citation_accurate"),
            "temporal_accurate": j.get("temporal_accurate"),
            "has_hallucination": bool(j.get("has_hallucination", False)),
            "refusal_outcome": j.get("refusal_outcome"),  # "correct_refusal" | "false_refusal" | "missed_refusal" | "partial_ok" | "not_applicable"
            "calc_correct": j.get("calc_correct"),  # True | False | None
            "ttft_ms": raw.get("ttft_ms"),
            "first_delta_ms": raw.get("first_delta_ms"),
            "first_paragraph_ms": raw.get("first_paragraph_ms"),
            "total_ms": raw.get("total_ms"),
            "success": bool(raw.get("success")),
            "protocol_failed": bool(raw.get("protocol_failed")),
            "http_status": raw.get("http_status"),
            "status": raw.get("status"),
            "tool_call_count": raw.get("tool_call_count", 0),
            "citation_count": len(raw.get("citations") or []),
            "evidence_review_state": (raw.get("evidence_review") or {}).get("state"),
        })

    n = len(rows)
    correct_cnt = sum(1 for r in rows if r["is_correct"])
    acc = correct_cnt / n if n else 0.0

    # Dimension averages
    dims = ["correctness", "completeness", "citation", "temporal", "readability", "relevance"]
    dim_means = {
        d: round(statistics.mean(r["scores"][d] for r in rows), 2)
        for d in dims
    }

    # Required points coverage
    cov_num = sum(r["required_points_covered"] for r in rows if r["required_points_covered"] is not None)
    cov_den = sum(r["required_points_total"] for r in rows if r["required_points_total"] is not None)

    # Citation accuracy (over rows where citations are applicable, i.e., citation_accurate is not None)
    cit_rows = [r for r in rows if r["citation_accurate"] is not None]
    cit_ok = sum(1 for r in cit_rows if r["citation_accurate"])

    # Temporal accuracy (over all rows or temporal-sensitive rows where temporal_accurate is not None)
    temp_rows = [r for r in rows if r["temporal_accurate"] is not None]
    temp_ok = sum(1 for r in temp_rows if r["temporal_accurate"])
    temp_cat_rows = [r for r in rows if r["category"] == "temporal_version"]
    temp_cat_ok = sum(1 for r in temp_cat_rows if r["is_correct"])

    # Hallucination rate
    hall_cnt = sum(1 for r in rows if r["has_hallucination"])

    # Refusal rates
    should_refuse = [r for r in rows if r["expected_behavior"] in ("refuse_missing_kb", "partial_answer_with_gap")]
    pure_refuse = [r for r in rows if r["expected_behavior"] == "refuse_missing_kb"]
    answerable = [r for r in rows if r["expected_behavior"] not in ("refuse_missing_kb",)]
    correct_refusal_cnt = sum(1 for r in pure_refuse if r["refusal_outcome"] == "correct_refusal")
    correct_refusal_incl_partial = sum(1 for r in should_refuse if r["refusal_outcome"] in ("correct_refusal", "partial_ok"))
    false_refusal_cnt = sum(1 for r in answerable if r["refusal_outcome"] == "false_refusal")

    # Calculation accuracy
    calc_rows = [r for r in rows if r["category"] == "numerical_calculation"]
    calc_ok = sum(1 for r in calc_rows if r["is_correct"])
    calc_all = [r for r in rows if r["calc_correct"] is not None]
    calc_all_ok = sum(1 for r in calc_all if r["calc_correct"])

    # Latencies (strictly distinguish TTFT, first_delta, first_paragraph, total)
    ttfts = [r["ttft_ms"] for r in rows if r["ttft_ms"] is not None]
    deltas = [r["first_delta_ms"] for r in rows if r["first_delta_ms"] is not None]
    p1s = [r["first_paragraph_ms"] for r in rows if r["first_paragraph_ms"] is not None]
    totals = [r["total_ms"] for r in rows if r["total_ms"] is not None]
    timeout_cnt = sum(
        1 for r in rows
        if r["protocol_failed"] and (r["total_ms"] or 0) >= 29000
    )
    api_err_cnt = sum(1 for r in rows if r["protocol_failed"] or not r["success"])

    # Within 2s proportions (over ALL 100 questions so failures count against denominator!)
    ttft_le_2s = sum(1 for r in rows if r["ttft_ms"] is not None and r["ttft_ms"] <= 2000)
    p1_le_2s = sum(1 for r in rows if r["first_paragraph_ms"] is not None and r["first_paragraph_ms"] <= 2000)
    total_le_2s = sum(1 for r in rows if r["success"] and r["total_ms"] is not None and r["total_ms"] <= 2000)

    # By category
    by_cat: dict[str, Any] = {}
    for cat in sorted({r["category"] for r in rows}):
        cr = [r for r in rows if r["category"] == cat]
        ck = sum(1 for r in cr if r["is_correct"])
        by_cat[cat] = {
            "count": len(cr),
            "correct": ck,
            "accuracy": round(ck / len(cr), 4),
            "accuracy_ci95": wilson_ci(ck, len(cr)),
            "mean_score": round(statistics.mean(r["total_score"] for r in cr), 2),
            "ttft_p50_ms": percentile([r["ttft_ms"] for r in cr if r["ttft_ms"] is not None], 0.50),
            "p1_p50_ms": percentile([r["first_paragraph_ms"] for r in cr if r["first_paragraph_ms"] is not None], 0.50),
            "total_p50_ms": percentile([r["total_ms"] for r in cr if r["total_ms"] is not None], 0.50),
            "veto_count": sum(1 for r in cr if r["veto_triggered"]),
        }

    # By difficulty
    by_diff: dict[str, Any] = {}
    for diff in ("easy", "medium", "hard"):
        dr = [r for r in rows if r["difficulty"] == diff]
        dk = sum(1 for r in dr if r["is_correct"])
        by_diff[diff] = {
            "count": len(dr),
            "correct": dk,
            "accuracy": round(dk / len(dr), 4) if dr else None,
            "accuracy_ci95": wilson_ci(dk, len(dr)),
            "mean_score": round(statistics.mean(r["total_score"] for r in dr), 2) if dr else None,
            "veto_count": sum(1 for r in dr if r["veto_triggered"]),
        }

    # Error categories histogram across failed items
    err_counter = Counter()
    for r in rows:
        if not r["is_correct"]:
            for ec in r["error_categories"]:
                err_counter[ec] += 1

    # Round 2 re-evaluation stats
    r2_rows = load_jsonl(EVAL_DIR / "judge_round2_reeval.jsonl")
    r2_disagree = sum(1 for x in r2_rows if x.get("disagreement_on_verdict") or abs(x.get("score_delta", 0)) >= 5)
    r2_verdict_flip = sum(1 for x in r2_rows if x.get("verdict_flipped"))

    qa_sum = {
        "total_questions": n,
        "evaluation_method": "Automated LLM-as-a-Judge (Gemini Helium, XHigh) — distinct from enterprise manual human verification",
        "correct_count": correct_cnt,
        "incorrect_count": n - correct_cnt,
        "overall_accuracy": round(acc, 4),
        "overall_accuracy_ci95": wilson_ci(correct_cnt, n),
        "mean_total_score": round(statistics.mean(r["total_score"] for r in rows), 2),
        "median_total_score": percentile([r["total_score"] for r in rows], 0.50),
        "dimension_means": dim_means,
        "veto_count": sum(1 for r in rows if r["veto_triggered"]),
        "citation_accuracy": {
            "accurate": cit_ok,
            "denominator": len(cit_rows),
            "rate": round(cit_ok / len(cit_rows), 4) if cit_rows else None,
        },
        "required_points_coverage": {
            "covered": cov_num,
            "total": cov_den,
            "rate": round(cov_num / cov_den, 4) if cov_den else None,
        },
        "hallucination": {
            "count": hall_cnt,
            "denominator": n,
            "rate": round(hall_cnt / n, 4),
        },
        "refusal": {
            "pure_refuse_correct": correct_refusal_cnt,
            "pure_refuse_denom": len(pure_refuse),
            "pure_refuse_rate": round(correct_refusal_cnt / len(pure_refuse), 4) if pure_refuse else None,
            "refuse_plus_partial_correct": correct_refusal_incl_partial,
            "refuse_plus_partial_denom": len(should_refuse),
            "refuse_plus_partial_rate": round(correct_refusal_incl_partial / len(should_refuse), 4) if should_refuse else None,
            "false_refusal_count": false_refusal_cnt,
            "false_refusal_denom": len(answerable),
            "false_refusal_rate": round(false_refusal_cnt / len(answerable), 4) if answerable else None,
        },
        "temporal_accuracy": {
            "temporal_cat_correct": temp_cat_ok,
            "temporal_cat_denom": len(temp_cat_rows),
            "temporal_cat_rate": round(temp_cat_ok / len(temp_cat_rows), 4) if temp_cat_rows else None,
            "all_applicable_correct": temp_ok,
            "all_applicable_denom": len(temp_rows),
            "all_applicable_rate": round(temp_ok / len(temp_rows), 4) if temp_rows else None,
        },
        "financial_calculation_accuracy": {
            "calc_cat_correct": calc_ok,
            "calc_cat_denom": len(calc_rows),
            "calc_cat_rate": round(calc_ok / len(calc_rows), 4) if calc_rows else None,
            "all_calc_items_correct": calc_all_ok,
            "all_calc_items_denom": len(calc_all),
            "all_calc_items_rate": round(calc_all_ok / len(calc_all), 4) if calc_all else None,
        },
        "latency_ms": {
            "ttft_first_visible_answer": latency_stats(ttfts),
            "first_answer_delta_draft": latency_stats(deltas),
            "first_verified_paragraph": latency_stats(p1s),
            "full_answer_total": latency_stats(totals),
            "within_2s": {
                "ttft_le_2s_count": ttft_le_2s,
                "ttft_le_2s_rate": round(ttft_le_2s / n, 4),
                "first_paragraph_le_2s_count": p1_le_2s,
                "first_paragraph_le_2s_rate": round(p1_le_2s / n, 4),
                "full_answer_le_2s_count": total_le_2s,
                "full_answer_le_2s_rate": round(total_le_2s / n, 4),
            },
        },
        "reliability": {
            "timeout_count": timeout_cnt,
            "timeout_rate": round(timeout_cnt / n, 4),
            "api_error_or_protocol_fail_count": api_err_cnt,
            "api_error_or_protocol_fail_rate": round(api_err_cnt / n, 4),
            "evidence_review_states": dict(Counter(r["evidence_review_state"] or "none" for r in rows)),
            "delivery_statuses": dict(Counter(r["status"] or "none" for r in rows)),
        },
        "targets_check": {
            "enterprise_accuracy_ge_85pct": acc >= 0.85,
            "enterprise_latency_le_2s_ttft_p50": (percentile(ttfts, 0.50) or 999999) <= 2000,
            "enterprise_latency_le_2s_first_paragraph_p50": (percentile(p1s, 0.50) or 999999) <= 2000,
            "enterprise_latency_le_2s_full_p50": (percentile(totals, 0.50) or 999999) <= 2000,
            "enterprise_latency_le_2s_full_mean": (statistics.mean(totals) if totals else 999999) <= 2000,
            "internal_accuracy_ge_92pct": acc >= 0.92,
        },
        "round2_reeval": {
            "reevaluated_count": len(r2_rows),
            "score_diff_ge_5_or_verdict_disagree": r2_disagree,
            "verdict_flipped_count": r2_verdict_flip,
        },
        "failure_error_categories": dict(err_counter.most_common()),
        "by_category": by_cat,
        "by_difficulty": by_diff,
    }

    # Export CSVs
    with (EVAL_DIR / "qa_metrics_overall.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["metric", "value"])
        flat = [
            ("overall_accuracy", qa_sum["overall_accuracy"]),
            ("ci95_low", qa_sum["overall_accuracy_ci95"]["low"]),
            ("ci95_high", qa_sum["overall_accuracy_ci95"]["high"]),
            ("mean_total_score", qa_sum["mean_total_score"]),
            ("median_total_score", qa_sum["median_total_score"]),
            ("veto_count", qa_sum["veto_count"]),
            ("dim_correctness_mean_40", dim_means["correctness"]),
            ("dim_completeness_mean_20", dim_means["completeness"]),
            ("dim_citation_mean_20", dim_means["citation"]),
            ("dim_temporal_mean_10", dim_means["temporal"]),
            ("dim_readability_mean_5", dim_means["readability"]),
            ("dim_relevance_mean_5", dim_means["relevance"]),
            ("citation_accuracy", qa_sum["citation_accuracy"]["rate"]),
            ("required_points_coverage", qa_sum["required_points_coverage"]["rate"]),
            ("hallucination_rate", qa_sum["hallucination"]["rate"]),
            ("pure_refuse_rate", qa_sum["refusal"]["pure_refuse_rate"]),
            ("false_refusal_rate", qa_sum["refusal"]["false_refusal_rate"]),
            ("temporal_cat_rate", qa_sum["temporal_accuracy"]["temporal_cat_rate"]),
            ("calc_cat_rate", qa_sum["financial_calculation_accuracy"]["calc_cat_rate"]),
            ("ttft_mean_ms", qa_sum["latency_ms"]["ttft_first_visible_answer"]["mean"]),
            ("ttft_p50_ms", qa_sum["latency_ms"]["ttft_first_visible_answer"]["p50"]),
            ("ttft_p95_ms", qa_sum["latency_ms"]["ttft_first_visible_answer"]["p95"]),
            ("ttft_p99_ms", qa_sum["latency_ms"]["ttft_first_visible_answer"]["p99"]),
            ("first_paragraph_mean_ms", qa_sum["latency_ms"]["first_verified_paragraph"]["mean"]),
            ("first_paragraph_p50_ms", qa_sum["latency_ms"]["first_verified_paragraph"]["p50"]),
            ("first_paragraph_p95_ms", qa_sum["latency_ms"]["first_verified_paragraph"]["p95"]),
            ("full_total_mean_ms", qa_sum["latency_ms"]["full_answer_total"]["mean"]),
            ("full_total_p50_ms", qa_sum["latency_ms"]["full_answer_total"]["p50"]),
            ("full_total_p95_ms", qa_sum["latency_ms"]["full_answer_total"]["p95"]),
            ("full_total_p99_ms", qa_sum["latency_ms"]["full_answer_total"]["p99"]),
            ("ttft_le_2s_rate", qa_sum["latency_ms"]["within_2s"]["ttft_le_2s_rate"]),
            ("first_paragraph_le_2s_rate", qa_sum["latency_ms"]["within_2s"]["first_paragraph_le_2s_rate"]),
            ("full_answer_le_2s_rate", qa_sum["latency_ms"]["within_2s"]["full_answer_le_2s_rate"]),
            ("timeout_rate", qa_sum["reliability"]["timeout_rate"]),
            ("api_error_rate", qa_sum["reliability"]["api_error_or_protocol_fail_rate"]),
        ]
        for k, v in flat:
            w.writerow([k, v])

    with (EVAL_DIR / "qa_metrics_by_category.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["category", "count", "correct", "accuracy", "ci95_low", "ci95_high", "mean_score", "veto_count", "ttft_p50_ms", "p1_p50_ms", "total_p50_ms"])
        for cat, d in by_cat.items():
            w.writerow([cat, d["count"], d["correct"], d["accuracy"], d["accuracy_ci95"]["low"], d["accuracy_ci95"]["high"], d["mean_score"], d["veto_count"], d["ttft_p50_ms"], d["p1_p50_ms"], d["total_p50_ms"]])

    with (EVAL_DIR / "qa_metrics_by_difficulty.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["difficulty", "count", "correct", "accuracy", "ci95_low", "ci95_high", "mean_score", "veto_count"])
        for diff, d in by_diff.items():
            w.writerow([diff, d["count"], d["correct"], d["accuracy"], d["accuracy_ci95"]["low"], d["accuracy_ci95"]["high"], d["mean_score"], d["veto_count"]])

    with (EVAL_DIR / "qa_per_question_scores.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow([
            "question_id", "category", "difficulty", "expected_behavior",
            "correctness_40", "completeness_20", "citation_20", "temporal_10", "readability_5", "relevance_5",
            "total_score", "is_correct", "veto_triggered", "veto_reasons", "error_categories",
            "ttft_ms", "first_paragraph_ms", "total_ms", "status", "evidence_review_state", "tool_calls", "citations",
        ])
        for r in rows:
            s = r["scores"]
            w.writerow([
                r["question_id"], r["category"], r["difficulty"], r["expected_behavior"],
                s["correctness"], s["completeness"], s["citation"], s["temporal"], s["readability"], s["relevance"],
                r["total_score"], r["is_correct"], r["veto_triggered"], ";".join(r["veto_reasons"]), ";".join(r["error_categories"]),
                r["ttft_ms"], r["first_paragraph_ms"], r["total_ms"], r["status"], r["evidence_review_state"], r["tool_call_count"], r["citation_count"],
            ])

    return qa_sum


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--stage", choices=("retrieval", "qa", "all"), default="all")
    args = parser.parse_args()

    out_path = EVAL_DIR / "metrics_summary.json"
    summary: dict[str, Any] = {}
    if out_path.exists():
        summary = json.loads(out_path.read_text(encoding="utf-8"))

    if args.stage in ("retrieval", "all"):
        ret_sum = compute_retrieval_summary()
        summary["retrieval"] = ret_sum
        # Print crisp table
        print("=== RETRIEVAL METRICS SUMMARY ===")
        for p in PIPELINES:
            d = ret_sum["pipelines"][p]
            print(
                f"{p:20s} | ok={d['request_success_rate']:.3f} "
                f"| H@1={d['hit@1']:.4f} H@3={d['hit@3']:.4f} H@5={d['hit@5']:.4f} H@10={d['hit@10']:.4f} "
                f"| P@5={d['precision@5']:.4f} R@5={d['recall@5']:.4f} R@10={d['recall@10']:.4f} "
                f"| MRR@10={d['mrr@10']:.4f} NDCG@10={d['ndcg@10']:.4f} "
                f"| Temp={d['temporal_pass_count']}/{d['temporal_denominator']} "
                f"| OOS(low)={d['oos_recognition_low_count']}/{d['oos_denominator']} "
                f"| P50={d['client_latency_ms']['p50']}ms P95={d['client_latency_ms']['p95']}ms Mean={d['client_latency_ms']['mean']}ms"
            )
        if ret_sum.get("deltas"):
            print("--- DELTAS ---")
            for k, v in ret_sum["deltas"].items():
                print(f"  {k}: {json.dumps(v, ensure_ascii=False)}")

    if args.stage in ("qa", "all"):
        qa_sum = compute_qa_summary()
        summary["qa"] = qa_sum
        if "overall_accuracy" in qa_sum:
            print("\n=== QA METRICS SUMMARY ===")
            print(
                f"Acc={qa_sum['overall_accuracy']*100:.1f}% (CI95 [{qa_sum['overall_accuracy_ci95']['low']*100:.1f}%, {qa_sum['overall_accuracy_ci95']['high']*100:.1f}%]) "
                f"| MeanScore={qa_sum['mean_total_score']} | Vetoes={qa_sum['veto_count']} "
                f"| CitAcc={qa_sum['citation_accuracy']['rate']} | ReqCov={qa_sum['required_points_coverage']['rate']} "
                f"| Hall={qa_sum['hallucination']['rate']}"
            )
            print(
                f"Latency: TTFT P50={qa_sum['latency_ms']['ttft_first_visible_answer']['p50']}ms P95={qa_sum['latency_ms']['ttft_first_visible_answer']['p95']}ms | "
                f"P1 P50={qa_sum['latency_ms']['first_verified_paragraph']['p50']}ms | "
                f"Total P50={qa_sum['latency_ms']['full_answer_total']['p50']}ms P95={qa_sum['latency_ms']['full_answer_total']['p95']}ms | "
                f"<=2s: TTFT={qa_sum['latency_ms']['within_2s']['ttft_le_2s_rate']*100:.1f}%, P1={qa_sum['latency_ms']['within_2s']['first_paragraph_le_2s_rate']*100:.1f}%, Full={qa_sum['latency_ms']['within_2s']['full_answer_le_2s_rate']*100:.1f}%"
            )

    out_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"\nSaved {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
