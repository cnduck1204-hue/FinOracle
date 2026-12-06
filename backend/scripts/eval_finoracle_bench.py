"""FinOracle-Bench 统一评测脚本：支持检索层四组消融（structured-hybrid / graph-hybrid × rerank=False/True）
与端到端问答评测（自动估算准确率、拒答拆分、证据支持率、可信度分布、真实 TTFT / 工具调用计数）。

用法：
  cd backend
  uv run python scripts/eval_finoracle_bench.py --mode retrieval --out eval/results_retrieval.json
  uv run python scripts/eval_finoracle_bench.py --mode e2e --all --out eval/results_e2e.json
"""

import argparse
import asyncio
import json
import re
import statistics
import sys
import time
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.cache.search_cache import SearchCache, get_search_cache
from app.core.config import SearchCacheSettings
from app.db.session import SessionFactory
from app.rag.pipelines import (
    GRAPH_HYBRID_PIPELINE,
    STRUCTURED_PIPELINE,
    get_pipeline_registry,
)
from app.schemas.search import SearchRequest
from app.services.search import search

RETRIEVAL_GROUPS: tuple[tuple[str, str, bool], ...] = (
    ("structured-hybrid", STRUCTURED_PIPELINE, False),
    ("structured-hybrid-rerank", STRUCTURED_PIPELINE, True),
    ("graph-hybrid", GRAPH_HYBRID_PIPELINE, False),
    ("graph-hybrid-rerank", GRAPH_HYBRID_PIPELINE, True),
)


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = (len(ordered) - 1) * p
    lo = int(idx)
    hi = min(lo + 1, len(ordered) - 1)
    frac = idx - lo
    return ordered[lo] * (1 - frac) + ordered[hi] * frac


def _distribution(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"count": 0, "mean": None, "p50": None, "min": None, "max": None}
    return {
        "count": len(values),
        "mean": round(statistics.mean(values), 2),
        "p50": round(percentile(values, 0.50), 2),
        "min": round(min(values), 2),
        "max": round(max(values), 2),
    }


def load_bench(path: Path) -> list[dict[str, Any]]:
    items = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            items.append(json.loads(line))
    return items


def _eval_hits(item: dict[str, Any], results: list[Any], k: int) -> dict[str, float]:
    top = results[:k]
    exp_docs = set(item.get("expected_documents") or [])
    exp_arts = set(item.get("expected_articles") or [])

    hit_docs = {r.document.title for r in top}
    doc_recall = len(exp_docs & hit_docs) / len(exp_docs) if exp_docs else 1.0
    all_docs_hit = 1.0 if exp_docs.issubset(hit_docs) else 0.0
    multi_doc_hit = (
        1.0 if (len(exp_docs) >= 2 and len(exp_docs & hit_docs) >= 2) else 0.0
    )

    if exp_arts:
        hit_arts = {
            r.article for r in top if (not exp_docs or r.document.title in exp_docs)
        }
        art_recall = len(exp_arts & hit_arts) / len(exp_arts)
    else:
        art_recall = doc_recall

    rr = 0.0
    for rank, r in enumerate(top, start=1):
        doc_ok = (not exp_docs) or (r.document.title in exp_docs)
        art_ok = (not exp_arts) or (r.article in exp_arts)
        if doc_ok and art_ok:
            rr = 1.0 / rank
            break

    return {
        "doc_recall": doc_recall,
        "all_docs_hit": all_docs_hit,
        "multi_doc_hit": multi_doc_hit,
        "art_recall": art_recall,
        "mrr": rr,
    }


def parse_sse_stream_lines(
    lines_with_ms: Iterable[tuple[float, str]],
) -> dict[str, Any]:
    """解析 SSE 原始行（带到达毫秒时间戳），返回 TTFT、工具计数与终态信息。"""
    event_name = ""
    ttft_ms: float | None = None
    done_payload: dict[str, Any] | None = None
    error_payload: dict[str, Any] | None = None
    seen_protocol_frame = False
    completed_tool_ids: set[str] = set()
    seen_tool_events = 0
    tool_events: list[dict[str, Any]] = []

    for elapsed_ms, raw_line in lines_with_ms:
        line = raw_line.rstrip("\r\n")
        if not line:
            event_name = ""
            continue
        if line.startswith("event:"):
            event_name = line[6:].strip()
            continue
        if not line.startswith("data:"):
            continue
        data_str = line[5:].strip()
        if not data_str:
            continue
        try:
            data = json.loads(data_str)
        except ValueError:
            continue

        if event_name in (
            "turn",
            "model",
            "progress",
            "tool",
            "answer_delta",
            "paragraph",
            "done",
        ):
            seen_protocol_frame = True

        if event_name == "answer_delta":
            text = data.get("text") if isinstance(data, dict) else None
            if ttft_ms is None and isinstance(text, str) and text.strip():
                ttft_ms = round(elapsed_ms, 1)
        elif event_name == "tool" and isinstance(data, dict):
            seen_tool_events += 1
            state = data.get("state")
            tool_id = data.get("id")
            if state in ("completed", "failed", "interrupted") and tool_id:
                completed_tool_ids.add(str(tool_id))
                tool_events.append(
                    {
                        "id": str(tool_id),
                        "tool": data.get("tool"),
                        "state": state,
                        "t_ms": round(elapsed_ms, 1),
                    }
                )
        elif event_name == "done" and isinstance(data, dict):
            done_payload = data
        elif event_name == "error" and isinstance(data, dict):
            error_payload = data

    protocol_failed = done_payload is None or error_payload is not None
    if completed_tool_ids:
        tool_observation = "observed"
    elif seen_protocol_frame and not protocol_failed:
        tool_observation = "confirmed_zero"
    else:
        tool_observation = "missing"

    return {
        "ttft_ms": ttft_ms,
        "tool_calls": len(completed_tool_ids)
        if tool_observation != "missing"
        else None,
        "tool_observation": tool_observation,
        "seen_tool_events": seen_tool_events,
        "tool_events": tool_events,
        "done_payload": done_payload or {},
        "error_payload": error_payload,
        "protocol_failed": protocol_failed,
    }


def rotated_groups(index: int) -> list[tuple[str, str, bool]]:
    """按题索引轮换四组顺序，减少固定先后顺序带来的网络与连接池偏差。"""
    n = len(RETRIEVAL_GROUPS)
    shift = index % n
    return list(RETRIEVAL_GROUPS[shift:] + RETRIEVAL_GROUPS[:shift])


async def run_retrieval_eval(
    bench_path: Path,
    out_path: Path | None,
    *,
    top_k: int = 8,
    online_k: int = 5,
    warm_samples: int = 15,
) -> dict[str, Any]:
    items = [
        q
        for q in load_bench(bench_path)
        if q.get("eval_retrieval", True) and not q.get("should_refuse", False)
    ]
    registry = get_pipeline_registry()
    no_cache = SearchCache(settings=SearchCacheSettings(search_cache_enabled=False))

    per_group_latencies: dict[str, list[float]] = {g[0]: [] for g in RETRIEVAL_GROUPS}
    per_group_r5: dict[str, list[dict[str, float]]] = {
        g[0]: [] for g in RETRIEVAL_GROUPS
    }
    per_group_r8: dict[str, list[dict[str, float]]] = {
        g[0]: [] for g in RETRIEVAL_GROUPS
    }
    per_group_by_cat: dict[str, dict[str, list[dict[str, float]]]] = {
        g[0]: defaultdict(list) for g in RETRIEVAL_GROUPS
    }
    per_group_details: dict[str, list[dict[str, Any]]] = {
        g[0]: [] for g in RETRIEVAL_GROUPS
    }
    per_group_rerank_exec: dict[str, int] = {g[0]: 0 for g in RETRIEVAL_GROUPS}
    per_group_rerank_fallback: dict[str, int] = {g[0]: 0 for g in RETRIEVAL_GROUPS}

    for idx, q in enumerate(items):
        for group_name, pipe, use_rerank in rotated_groups(idx):
            req = SearchRequest(
                query=q["query"],
                pipeline=pipe,
                top_k=top_k,
                include_repealed=bool(q.get("include_repealed", False)),
                rerank=use_rerank,
            )
            t0 = time.perf_counter()
            async with SessionFactory() as db:
                res = await search(req, db, registry, cache=no_cache)
            elapsed_ms = (time.perf_counter() - t0) * 1000
            per_group_latencies[group_name].append(elapsed_ms)

            rerank_executed = any(r.rerank_score is not None for r in res.results)
            if use_rerank:
                if rerank_executed:
                    per_group_rerank_exec[group_name] += 1
                elif len(res.results) > 1:
                    per_group_rerank_fallback[group_name] += 1

            m5 = _eval_hits(q, res.results, online_k)
            m8 = _eval_hits(q, res.results, top_k)
            per_group_r5[group_name].append(m5)
            per_group_r8[group_name].append(m8)
            per_group_by_cat[group_name][q["category"]].append(m8)
            per_group_details[group_name].append(
                {
                    "id": q["id"],
                    "category": q["category"],
                    "latency_ms": round(elapsed_ms, 1),
                    "result_count": len(res.results),
                    "rerank_executed": rerank_executed,
                    f"doc_recall@{online_k}": round(m5["doc_recall"], 4),
                    f"art_recall@{online_k}": round(m5["art_recall"], 4),
                    f"doc_recall@{top_k}": round(m8["doc_recall"], 4),
                    f"art_recall@{top_k}": round(m8["art_recall"], 4),
                    f"mrr@{top_k}": round(m8["mrr"], 4),
                    "top_chunks": [
                        {
                            "chunk_id": r.chunk_id,
                            "document": r.document.title,
                            "article": r.article,
                            "score": round(r.score, 4),
                            "graph_rank": r.graph_rank,
                            "rerank_rank": r.rerank_rank,
                        }
                        for r in res.results
                    ],
                }
            )

    def avg(rows: list[dict[str, float]], key: str) -> float:
        return round(sum(r[key] for r in rows) / max(1, len(rows)), 4)

    report: dict[str, Any] = {
        "question_count": len(items),
        "config": {
            "top_k": top_k,
            "online_k": online_k,
            "cold_cache_mode": "both_layers_disabled",
            "group_rotation": True,
        },
        "pipelines": {},
    }

    for group_name, pipe, use_rerank in RETRIEVAL_GROUPS:
        r5 = per_group_r5[group_name]
        r8 = per_group_r8[group_name]
        latencies = per_group_latencies[group_name]
        by_cat = per_group_by_cat[group_name]
        cat_summary = {
            cat: {
                "count": len(rows),
                f"doc_recall@{top_k}": avg(rows, "doc_recall"),
                f"all_docs_hit@{top_k}": avg(rows, "all_docs_hit"),
                f"multi_doc_hit@{top_k}": avg(rows, "multi_doc_hit"),
                f"art_recall@{top_k}": avg(rows, "art_recall"),
                f"mrr@{top_k}": avg(rows, "mrr"),
            }
            for cat, rows in sorted(by_cat.items())
        }

        report["pipelines"][group_name] = {
            "pipeline": pipe,
            "rerank": use_rerank,
            "rerank_executed_count": per_group_rerank_exec[group_name],
            "rerank_fallback_count": per_group_rerank_fallback[group_name],
            f"doc_recall@{online_k}": avg(r5, "doc_recall"),
            f"doc_recall@{top_k}": avg(r8, "doc_recall"),
            f"all_docs_hit@{top_k}": avg(r8, "all_docs_hit"),
            f"art_recall@{online_k}": avg(r5, "art_recall"),
            f"art_recall@{top_k}": avg(r8, "art_recall"),
            f"mrr@{online_k}": avg(r5, "mrr"),
            f"mrr@{top_k}": avg(r8, "mrr"),
            "latency_ms": {
                "mean": round(statistics.mean(latencies), 1) if latencies else 0.0,
                "p50": round(percentile(latencies, 0.50), 1),
                "p95": round(percentile(latencies, 0.95), 1),
            },
            "by_category": cat_summary,
            "details": per_group_details[group_name],
        }
        print(
            f"[{group_name}] doc_R@{online_k}={report['pipelines'][group_name][f'doc_recall@{online_k}']:.3f} "
            f"doc_R@{top_k}={report['pipelines'][group_name][f'doc_recall@{top_k}']:.3f} "
            f"art_R@{top_k}={report['pipelines'][group_name][f'art_recall@{top_k}']:.3f} "
            f"MRR@{top_k}={report['pipelines'][group_name][f'mrr@{top_k}']:.3f} "
            f"P50={report['pipelines'][group_name]['latency_ms']['p50']}ms "
            f"P95={report['pipelines'][group_name]['latency_ms']['p95']}ms "
            f"rerank_exec={per_group_rerank_exec[group_name]}/{len(items)}"
        )

    # 隔离预热后测热缓存延迟与命中率（graph-hybrid）
    live_cache = get_search_cache()
    warm_latencies: list[float] = []
    warm_hits = 0
    for q in items[:warm_samples]:
        req = SearchRequest(
            query=q["query"],
            pipeline=GRAPH_HYBRID_PIPELINE,
            top_k=online_k,
            include_repealed=bool(q.get("include_repealed", False)),
            rerank=False,
        )
        async with SessionFactory() as db:
            first = await search(req, db, registry, cache=live_cache)
        t0 = time.perf_counter()
        async with SessionFactory() as db:
            second = await search(req, db, registry, cache=live_cache)
        elapsed_ms = (time.perf_counter() - t0) * 1000
        warm_latencies.append(elapsed_ms)
        if [r.chunk_id for r in first.results] == [r.chunk_id for r in second.results]:
            warm_hits += 1

    report["warm_cache_graph_hybrid_ms"] = {
        "samples": len(warm_latencies),
        "consistent_hits": warm_hits,
        "hit_rate": round(warm_hits / max(1, len(warm_latencies)), 4),
        "mean": round(statistics.mean(warm_latencies), 2) if warm_latencies else 0.0,
        "p50": round(percentile(warm_latencies, 0.50), 2),
        "p95": round(percentile(warm_latencies, 0.95), 2),
    }
    print(f"[warm-cache graph-hybrid] {report['warm_cache_graph_hybrid_ms']}")

    if out_path:
        out_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    return report


_REFUSAL_MARKERS = (
    "未收录",
    "未找到",
    "没有找到",
    "无法确认",
    "没有规定",
    "未规定",
    "并未规定",
    "不存在",
    "无此",
    "依据不足",
    "不包含",
    "未提及",
    "无法依据",
    "并无",
    "无法核实",
    "无法核验",
    "没有收录",
    "暂未收录",
)
_CN_DATE_RE = re.compile(r"(\d{4})年(\d{1,2})月(\d{1,2})日")


def _fact_matches(kw: str, answer: str) -> bool:
    if kw in answer:
        return True
    match = _CN_DATE_RE.fullmatch(kw)
    if match:
        iso_date = (
            f"{match.group(1)}-{int(match.group(2)):02d}-{int(match.group(3)):02d}"
        )
        if iso_date in answer:
            return True
    return False


def _score_e2e_answer(
    item: dict[str, Any],
    payload: dict[str, Any],
    *,
    protocol_failed: bool = False,
) -> dict[str, Any]:
    answer = payload.get("answer") or ""
    status = payload.get("status") or ("protocol_error" if protocol_failed else "")
    citations = payload.get("citations") or []
    confidence = payload.get("confidence") or {}
    should_refuse = bool(item.get("should_refuse", False))

    if protocol_failed:
        return {
            "scoring_method": "auto_estimated",
            "manual_review": None,
            "accurate": False,
            "legacy_accurate": False,
            "has_citations": False,
            "citation_count": 0,
            "citation_doc_match": False,
            "confidence_score": None,
            "confidence_level": None,
        }

    if should_refuse:
        structured_refusal = status in (
            "insufficient_evidence",
            "refused",
            "insufficient",
        )
        textual_refusal = any(m in answer for m in _REFUSAL_MARKERS)
        has_citations = bool(citations)
        refusal_with_citations = textual_refusal and has_citations
        contradictory_refusal_phrase = (
            textual_refusal
            and status == "answered"
            and len(answer.strip()) > 120
            and has_citations
        )
        legacy_refused = structured_refusal or textual_refusal
        strict_refused = structured_refusal or (
            textual_refusal and not contradictory_refusal_phrase
        )
        return {
            "scoring_method": "auto_estimated",
            "manual_review": None,
            "accurate": strict_refused,
            "legacy_accurate": legacy_refused,
            "refused": strict_refused,
            "structured_refusal": structured_refusal,
            "textual_refusal": textual_refusal,
            "refusal_with_citations": refusal_with_citations,
            "contradictory_refusal_phrase": contradictory_refusal_phrase,
            "has_citations": has_citations,
            "citation_count": len(citations),
            "citation_doc_match": True,
            "confidence_score": confidence.get("score"),
            "confidence_level": confidence.get("level"),
        }

    key_facts = item.get("key_facts") or []
    matched_facts = sum(1 for kw in key_facts if _fact_matches(kw, answer))
    fact_ratio = matched_facts / len(key_facts) if key_facts else 1.0
    accurate = bool(answer.strip()) and (
        fact_ratio >= 0.5 or (len(key_facts) <= 2 and matched_facts >= 1)
    )
    exp_docs = set(item.get("expected_documents") or [])
    cited_docs = {
        c.get("document", {}).get("title")
        for c in citations
        if isinstance(c, dict) and c.get("document")
    }
    citation_doc_match = (
        bool(exp_docs & cited_docs) if (exp_docs and citations) else False
    )
    return {
        "scoring_method": "auto_estimated",
        "manual_review": None,
        "accurate": accurate,
        "legacy_accurate": accurate,
        "fact_ratio": round(fact_ratio, 3),
        "has_citations": bool(citations),
        "citation_count": len(citations),
        "citation_doc_match": citation_doc_match,
        "confidence_score": confidence.get("score"),
        "confidence_level": confidence.get("level"),
    }


async def run_e2e_eval(
    bench_path: Path,
    *,
    api_base: str,
    username: str,
    password: str,
    limit_per_category: int | None,
    out_path: Path | None,
    timeout: float = 180.0,
) -> dict[str, Any]:
    all_items = load_bench(bench_path)
    if limit_per_category is None:
        selected = all_items
    else:
        selected = []
        counts: dict[str, int] = defaultdict(int)
        for q in all_items:
            cat = q["category"]
            if counts[cat] < limit_per_category:
                selected.append(q)
                counts[cat] += 1

    async with httpx.AsyncClient(base_url=api_base, timeout=timeout) as client:
        login = await client.post(
            "/api/v1/auth/login",
            json={"identifier": username, "password": password},
        )
        login.raise_for_status()
        token = login.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

        results: list[dict[str, Any]] = []
        ttfts: list[float] = []
        totals: list[float] = []
        tool_counts: list[int] = []

        for idx, q in enumerate(selected, 1):
            sess = await client.post("/api/v1/chat/sessions", headers=headers)
            sess.raise_for_status()
            session_id = sess.json()["id"]

            t0 = time.perf_counter()
            raw_lines: list[tuple[float, str]] = []
            try:
                async with client.stream(
                    "POST",
                    "/api/v1/chat/stream",
                    headers=headers,
                    json={"session_id": session_id, "question": q["query"]},
                ) as resp:
                    resp.raise_for_status()
                    async for raw_line in resp.aiter_lines():
                        raw_lines.append(((time.perf_counter() - t0) * 1000, raw_line))
                parsed = parse_sse_stream_lines(raw_lines)
            except httpx.HTTPError as err:
                parsed = {
                    "ttft_ms": None,
                    "tool_calls": None,
                    "tool_observation": "missing",
                    "seen_tool_events": 0,
                    "tool_events": [],
                    "done_payload": {},
                    "error_payload": {"code": type(err).__name__},
                    "protocol_failed": True,
                }

            total_ms = round((time.perf_counter() - t0) * 1000, 1)
            totals.append(total_ms)
            if parsed["ttft_ms"] is not None:
                ttfts.append(parsed["ttft_ms"])
            if parsed["tool_calls"] is not None:
                tool_counts.append(parsed["tool_calls"])

            done_payload = parsed["done_payload"]
            scored = _score_e2e_answer(
                q, done_payload, protocol_failed=parsed["protocol_failed"]
            )
            row = {
                "id": q["id"],
                "category": q["category"],
                "should_refuse": q.get("should_refuse", False),
                "status": done_payload.get("status")
                if not parsed["protocol_failed"]
                else "protocol_error",
                "protocol_failed": parsed["protocol_failed"],
                "ttft_ms": parsed["ttft_ms"],
                "total_ms": total_ms,
                "tool_calls": parsed["tool_calls"],
                "tool_observation": parsed["tool_observation"],
                "tool_events": parsed["tool_events"],
                **scored,
                "answer_preview": (done_payload.get("answer") or "")[:140],
            }
            results.append(row)
            print(
                f"[{idx}/{len(selected)}] {q['id']} ({q['category']}) "
                f"acc={scored['accurate']} cit={scored.get('citation_count', 0)} "
                f"tools={row['tool_calls']} ttft={row['ttft_ms']}ms total={row['total_ms']}ms"
            )

    answerable = [r for r in results if not r["should_refuse"]]
    refusals = [r for r in results if r["should_refuse"]]
    protocol_failures = [r for r in results if r["protocol_failed"]]

    by_cat: dict[str, dict[str, Any]] = {}
    for cat in sorted({r["category"] for r in results}):
        rows = [r for r in results if r["category"] == cat]
        cat_ttfts = [r["ttft_ms"] for r in rows if r["ttft_ms"] is not None]
        cat_tools = [r["tool_calls"] for r in rows if r["tool_calls"] is not None]
        by_cat[cat] = {
            "count": len(rows),
            "accuracy": round(sum(1 for r in rows if r["accurate"]) / len(rows), 4),
            "legacy_accuracy": round(
                sum(1 for r in rows if r["legacy_accurate"]) / len(rows), 4
            ),
            "protocol_failures": sum(1 for r in rows if r["protocol_failed"]),
            "ttft_observed": len(cat_ttfts),
            "avg_ttft_ms": round(statistics.mean(cat_ttfts), 1) if cat_ttfts else None,
            "avg_total_ms": round(statistics.mean(r["total_ms"] for r in rows), 1),
            "avg_tool_calls": round(statistics.mean(cat_tools), 2)
            if cat_tools
            else None,
        }

    summary = {
        "scoring_method": "auto_estimated",
        "total_questions": len(results),
        "answerable_count": len(answerable),
        "refusal_count": len(refusals),
        "protocol_failure_count": len(protocol_failures),
        "overall_accuracy": round(
            sum(1 for r in results if r["accurate"]) / max(1, len(results)), 4
        ),
        "legacy_overall_accuracy": round(
            sum(1 for r in results if r["legacy_accurate"]) / max(1, len(results)), 4
        ),
        "answerable_accuracy": round(
            sum(1 for r in answerable if r["accurate"]) / max(1, len(answerable)), 4
        ),
        "refusal_accuracy": round(
            sum(1 for r in refusals if r["accurate"]) / max(1, len(refusals)), 4
        ),
        "refusal_breakdown": {
            "denominator": len(refusals),
            "structured_refusal": sum(
                1 for r in refusals if r.get("structured_refusal")
            ),
            "textual_refusal": sum(1 for r in refusals if r.get("textual_refusal")),
            "refusal_with_citations": sum(
                1 for r in refusals if r.get("refusal_with_citations")
            ),
            "contradictory_refusal_phrase": sum(
                1 for r in refusals if r.get("contradictory_refusal_phrase")
            ),
        },
        "evidence_support_rate": round(
            sum(1 for r in answerable if r["has_citations"]) / max(1, len(answerable)),
            4,
        ),
        "citation_doc_accuracy": round(
            sum(1 for r in answerable if r["citation_doc_match"])
            / max(1, sum(1 for r in answerable if r["has_citations"])),
            4,
        ),
        "confidence_by_type": {
            "answerable_accurate": _distribution(
                [
                    float(r["confidence_score"])
                    for r in answerable
                    if r["accurate"] and r["confidence_score"] is not None
                ]
            ),
            "answerable_inaccurate": _distribution(
                [
                    float(r["confidence_score"])
                    for r in answerable
                    if not r["accurate"] and r["confidence_score"] is not None
                ]
            ),
            "refusal_structured": _distribution(
                [
                    float(r["confidence_score"])
                    for r in refusals
                    if r.get("structured_refusal") and r["confidence_score"] is not None
                ]
            ),
            "refusal_textual_only": _distribution(
                [
                    float(r["confidence_score"])
                    for r in refusals
                    if not r.get("structured_refusal")
                    and r.get("textual_refusal")
                    and r["confidence_score"] is not None
                ]
            ),
        },
        "tool_stats": {
            "observed_questions": len(tool_counts),
            "mean": round(statistics.mean(tool_counts), 2) if tool_counts else None,
            "max": max(tool_counts) if tool_counts else None,
            "multi_tool_questions": sum(1 for c in tool_counts if c >= 2),
        },
        "latency_ms": {
            "ttft_observed_count": len(ttfts),
            "ttft_coverage": round(len(ttfts) / max(1, len(results)), 4),
            "ttft_p50": round(percentile(ttfts, 0.50), 1) if ttfts else None,
            "ttft_p95": round(percentile(ttfts, 0.95), 1) if ttfts else None,
            "total_p50": round(percentile(totals, 0.50), 1),
            "total_p95": round(percentile(totals, 0.95), 1),
        },
        "by_category": by_cat,
        "failure_attribution": _build_failure_attribution(results),
        "details": results,
    }
    print(
        json.dumps(
            {k: v for k, v in summary.items() if k != "details"},
            ensure_ascii=False,
            indent=2,
        )
    )
    if out_path:
        out_path.write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    return summary


def attribute_failure(row: dict[str, Any]) -> str | None:
    """对未通过严格自动口径的 E2E 题目做阶段归因。"""
    if row.get("accurate"):
        return None
    if row.get("protocol_failed"):
        return "protocol_error"
    if row.get("should_refuse"):
        if row.get("contradictory_refusal_phrase"):
            return "over_extrapolation"
        if row.get("refusal_with_citations") and row.get("textual_refusal"):
            return "refusal_with_citations"
        return "refusal_miss"
    if row.get("status") == "partial":
        return "delivery_drop"
    if not row.get("has_citations") or not row.get("citation_doc_match"):
        return "retrieval_miss"
    return "generation_error"


def _build_failure_attribution(results: list[dict[str, Any]]) -> dict[str, Any]:
    counts: dict[str, int] = defaultdict(int)
    cases: list[dict[str, Any]] = []
    for row in results:
        stage = attribute_failure(row)
        if stage is None:
            continue
        counts[stage] += 1
        cases.append(
            {
                "id": row["id"],
                "category": row["category"],
                "stage": stage,
                "status": row.get("status"),
                "legacy_accurate": row.get("legacy_accurate"),
            }
        )
    return {"total_failed": len(cases), "by_stage": dict(counts), "cases": cases}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("retrieval", "e2e"), required=True)
    parser.add_argument(
        "--bench", type=Path, default=Path("eval/finoracle_bench.jsonl")
    )
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--api-base", default="http://127.0.0.1:8001")
    parser.add_argument("--username", default="admin")
    parser.add_argument("--password", default="Admin@123456")
    parser.add_argument("--limit-per-category", type=int, default=4)
    parser.add_argument(
        "--all",
        action="store_true",
        dest="run_all",
        help="运行全量评测集（忽略 --limit-per-category）",
    )
    parser.add_argument("--timeout", type=float, default=180.0)
    args = parser.parse_args()

    if args.mode == "retrieval":
        asyncio.run(run_retrieval_eval(args.bench, args.out))
    else:
        asyncio.run(
            run_e2e_eval(
                args.bench,
                api_base=args.api_base,
                username=args.username,
                password=args.password,
                limit_per_category=None if args.run_all else args.limit_per_category,
                out_path=args.out,
                timeout=args.timeout,
            )
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
