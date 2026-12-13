"""FinOracle v2 综合评测脚本：覆盖全文检索（三方案对比 + 时效过滤 + 检索可信度评估）
与 LLM 智能问答（SSE 端到端 + 内容/引用/拒答/可信度校准评估）。

用法：
  cd backend
  uv run python scripts/eval_v2_suite.py --mode search --out eval/results_v2_search.json
  uv run python scripts/eval_v2_suite.py --mode qa --out eval/results_v2_qa.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import statistics
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

import httpx

SEARCH_PIPELINES: tuple[tuple[str, str, bool | None], ...] = (
    ("structured-hybrid", "structured-hybrid", False),
    ("graph-hybrid", "graph-hybrid", False),
    ("graph-hybrid-rerank", "graph-hybrid-rerank", True),
)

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
    "暂不足以回答",
    "未见",
)

_CN_DATE_RE = re.compile(r"(\d{4})年(\d{1,2})月(\d{1,2})日")
_NUM_MAP = {
    "10年": "十年",
    "十年": "10年",
    "5个工作日": "五个工作日",
    "五个工作日": "5个工作日",
    "15个工作日": "十五个工作日",
    "十五个工作日": "15个工作日",
    "90个自然日": "九十个自然日",
    "九十个自然日": "90个自然日",
    "15日": "十五日",
    "十五日": "15日",
    "30日": "三十日",
    "三十日": "30日",
    "1000万元": "一千万元",
    "一千万元": "1000万元",
    "5日": "五日",
    "五日": "5日",
    "20日": "二十日",
    "二十日": "20日",
    "3年": "三年",
    "三年": "3年",
    "6年": "六年",
    "六年": "6年",
    "12个月": "十二个月",
    "十二个月": "12个月",
    "6个月": "六个月",
    "六个月": "6个月",
    "10亿": "十亿",
    "十亿": "10亿",
    "3家": "三家",
    "三家": "3家",
    "1/3": "三分之一",
    "三分之一": "1/3",
    "7天": "七天",
    "七天": "7天",
}


def load_dotenv(env_path: Path) -> dict[str, str]:
    vals: dict[str, str] = {}
    if not env_path.exists():
        return vals
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        vals[k.strip()] = v.strip().strip('"').strip("'")
    return vals


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = (len(ordered) - 1) * p
    lo = int(idx)
    hi = min(lo + 1, len(ordered) - 1)
    frac = idx - lo
    return ordered[lo] * (1 - frac) + ordered[hi] * frac


def distribution(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"count": 0, "mean": None, "p50": None, "min": None, "max": None}
    return {
        "count": len(values),
        "mean": round(statistics.mean(values), 2),
        "p50": round(percentile(values, 0.50), 2),
        "min": round(min(values), 2),
        "max": round(max(values), 2),
    }


def load_suite(path: Path, track: str) -> list[dict[str, Any]]:
    items = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        row = json.loads(line)
        if row.get("track") == track:
            items.append(row)
    return items


def fact_matches(kw: str, answer: str) -> bool:
    if kw in answer:
        return True
    alt = _NUM_MAP.get(kw)
    if alt and alt in answer:
        return True
    m = _CN_DATE_RE.fullmatch(kw)
    if m:
        iso = f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
        if iso in answer:
            return True
    return False


async def login_token(
    client: httpx.AsyncClient, username: str, password: str
) -> dict[str, str]:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"identifier": username, "password": password},
    )
    resp.raise_for_status()
    token = resp.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def eval_search_hits(item: dict[str, Any], results: list[dict[str, Any]], k: int) -> dict[str, Any]:
    top = results[:k]
    exp_docs = set(item.get("expected_documents") or [])
    exp_arts = set(item.get("expected_articles") or [])
    forb_docs = set(item.get("forbidden_documents") or [])

    hit_docs = {r["document"]["title"] for r in top}
    forbidden_hit = bool(forb_docs & hit_docs)

    if exp_docs:
        doc_recall = len(exp_docs & hit_docs) / len(exp_docs)
        all_docs_hit = 1.0 if exp_docs.issubset(hit_docs) else 0.0
        multi_doc_hit = 1.0 if (len(exp_docs) >= 2 and len(exp_docs & hit_docs) >= 2) else 0.0
    else:
        doc_recall = None
        all_docs_hit = None
        multi_doc_hit = None

    if exp_arts:
        hit_arts = {
            r.get("article")
            for r in top
            if (not exp_docs or r["document"]["title"] in exp_docs)
        }
        art_recall = len(exp_arts & hit_arts) / len(exp_arts)
    elif exp_docs:
        art_recall = doc_recall
    else:
        art_recall = None

    rr = None
    if exp_docs or exp_arts:
        rr = 0.0
        for rank, r in enumerate(top, start=1):
            doc_ok = (not exp_docs) or (r["document"]["title"] in exp_docs)
            art_ok = (not exp_arts) or (r.get("article") in exp_arts)
            if doc_ok and art_ok:
                rr = 1.0 / rank
                break

    return {
        "doc_recall": doc_recall,
        "all_docs_hit": all_docs_hit,
        "multi_doc_hit": multi_doc_hit,
        "art_recall": art_recall,
        "mrr": rr,
        "forbidden_hit": forbidden_hit,
    }


async def run_search_eval(
    suite_path: Path,
    *,
    api_base: str,
    username: str,
    password: str,
    out_path: Path | None,
    top_k: int = 8,
) -> dict[str, Any]:
    items = load_suite(suite_path, "search")
    async with httpx.AsyncClient(base_url=api_base, timeout=60.0) as client:
        headers = await login_token(client, username, password)
        report: dict[str, Any] = {
            "suite": str(suite_path),
            "question_count": len(items),
            "top_k": top_k,
            "pipelines": {},
        }

        for group_name, pipe, use_rerank in SEARCH_PIPELINES:
            details: list[dict[str, Any]] = []
            latencies: list[float] = []
            by_cat: dict[str, list[dict[str, Any]]] = defaultdict(list)

            for item in items:
                body: dict[str, Any] = {
                    "query": item["query"],
                    "pipeline": pipe,
                    "top_k": top_k,
                }
                if use_rerank is not None:
                    body["rerank"] = use_rerank
                if item.get("search_params"):
                    body.update(item["search_params"])

                t0 = time.perf_counter()
                resp = await client.post("/api/v1/search", headers=headers, json=body)
                elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
                resp.raise_for_status()
                data = resp.json()
                latencies.append(elapsed_ms)

                results = data.get("results") or []
                overall_conf = data.get("confidence") or {}
                m5 = eval_search_hits(item, results, 5)
                m8 = eval_search_hits(item, results, top_k)

                row = {
                    "id": item["id"],
                    "category": item["category"],
                    "query": item["query"],
                    "is_out_of_scope": bool(item.get("is_out_of_scope", False)),
                    "expected_documents": item.get("expected_documents") or [],
                    "expected_articles": item.get("expected_articles") or [],
                    "forbidden_documents": item.get("forbidden_documents") or [],
                    "expected_confidence_level": item.get("expected_confidence_level"),
                    "latency_ms": elapsed_ms,
                    "result_count": len(results),
                    "overall_confidence": overall_conf,
                    "top1_confidence": results[0].get("confidence") if results else None,
                    "metrics@5": m5,
                    "metrics@8": m8,
                    "top_results": [
                        {
                            "rank": idx,
                            "chunk_id": r["chunk_id"],
                            "document": r["document"]["title"],
                            "article": r.get("article"),
                            "validity_status": r["version"]["validity_status"],
                            "effective_date": r["version"].get("effective_date"),
                            "score": round(r["score"], 4),
                            "dense_rank": r.get("dense_rank"),
                            "dense_score": round(r["dense_score"], 4) if r.get("dense_score") is not None else None,
                            "keyword_rank": r.get("keyword_rank"),
                            "graph_rank": r.get("graph_rank"),
                            "rerank_rank": r.get("rerank_rank"),
                            "rerank_score": round(r["rerank_score"], 4) if r.get("rerank_score") is not None else None,
                            "retrieval_source": r.get("retrieval_source"),
                            "confidence": r.get("confidence"),
                            "snippet": (r.get("content") or "").replace("\n", " ")[:120],
                        }
                        for idx, r in enumerate(results, start=1)
                    ],
                }
                details.append(row)
                by_cat[item["category"]].append(row)

            def avg_metric(rows: list[dict[str, Any]], scope: str, key: str) -> float | None:
                vals = [r[scope][key] for r in rows if r[scope][key] is not None]
                return round(statistics.mean(vals), 4) if vals else None

            in_scope_rows = [
                r for r in details if not r["is_out_of_scope"] and r["expected_documents"]
            ]
            oos_rows = [r for r in details if r["is_out_of_scope"]]
            temporal_rows = [r for r in details if r["category"] == "search_temporal_filter"]

            cat_summary = {}
            for cat, rows in sorted(by_cat.items()):
                conf_scores = [
                    float(r["overall_confidence"]["score"])
                    for r in rows
                    if r["overall_confidence"].get("score") is not None
                ]
                levels = defaultdict(int)
                for r in rows:
                    lvl = r["overall_confidence"].get("level")
                    if lvl:
                        levels[lvl] += 1
                cat_summary[cat] = {
                    "count": len(rows),
                    "doc_recall@5": avg_metric(rows, "metrics@5", "doc_recall"),
                    "doc_recall@8": avg_metric(rows, "metrics@8", "doc_recall"),
                    "art_recall@5": avg_metric(rows, "metrics@5", "art_recall"),
                    "art_recall@8": avg_metric(rows, "metrics@8", "art_recall"),
                    "mrr@8": avg_metric(rows, "metrics@8", "mrr"),
                    "multi_doc_hit@8": avg_metric(rows, "metrics@8", "multi_doc_hit"),
                    "forbidden_hits": sum(1 for r in rows if r["metrics@8"]["forbidden_hit"]),
                    "confidence_dist": distribution(conf_scores),
                    "confidence_levels": dict(levels),
                }

            in_scope_confs = [
                float(r["overall_confidence"]["score"])
                for r in in_scope_rows
                if r["overall_confidence"].get("score") is not None
            ]
            oos_confs = [
                float(r["overall_confidence"]["score"])
                for r in oos_rows
                if r["overall_confidence"].get("score") is not None
            ]

            report["pipelines"][group_name] = {
                "pipeline": pipe,
                "rerank": use_rerank,
                "in_scope_count": len(in_scope_rows),
                "doc_recall@5": avg_metric(in_scope_rows, "metrics@5", "doc_recall"),
                "doc_recall@8": avg_metric(in_scope_rows, "metrics@8", "doc_recall"),
                "art_recall@5": avg_metric(in_scope_rows, "metrics@5", "art_recall"),
                "art_recall@8": avg_metric(in_scope_rows, "metrics@8", "art_recall"),
                "mrr@8": avg_metric(in_scope_rows, "metrics@8", "mrr"),
                "temporal_forbidden_leaks": sum(
                    1 for r in temporal_rows if r["metrics@8"]["forbidden_hit"]
                ),
                "confidence_summary": {
                    "in_scope": distribution(in_scope_confs),
                    "out_of_scope": distribution(oos_confs),
                    "oos_high_false_positives": sum(
                        1 for r in oos_rows if r["overall_confidence"].get("level") == "high"
                    ),
                    "oos_medium_or_high": sum(
                        1
                        for r in oos_rows
                        if r["overall_confidence"].get("level") in ("medium", "high")
                    ),
                },
                "latency_ms": {
                    "mean": round(statistics.mean(latencies), 1),
                    "p50": round(percentile(latencies, 0.50), 1),
                    "p95": round(percentile(latencies, 0.95), 1),
                },
                "by_category": cat_summary,
                "details": details,
            }
            p_sum = report["pipelines"][group_name]
            print(
                f"[{group_name}] doc_R@5={p_sum['doc_recall@5']} doc_R@8={p_sum['doc_recall@8']} "
                f"art_R@8={p_sum['art_recall@8']} MRR@8={p_sum['mrr@8']} "
                f"leaks={p_sum['temporal_forbidden_leaks']} "
                f"conf_in={p_sum['confidence_summary']['in_scope']['mean']} "
                f"conf_oos={p_sum['confidence_summary']['out_of_scope']['mean']} "
                f"P50={p_sum['latency_ms']['p50']}ms"
            )

    if out_path:
        out_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    return report


def parse_sse(lines_with_ms: list[tuple[float, str]]) -> dict[str, Any]:
    event_name = ""
    ttft_ms: float | None = None
    done_payload: dict[str, Any] | None = None
    error_payload: dict[str, Any] | None = None
    completed_tool_ids: set[str] = set()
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
        if event_name == "answer_delta" and isinstance(data, dict):
            text = data.get("text")
            if ttft_ms is None and isinstance(text, str) and text.strip():
                ttft_ms = round(elapsed_ms, 1)
        elif event_name == "tool" and isinstance(data, dict):
            state = data.get("state")
            tid = data.get("id")
            if state in ("completed", "failed", "interrupted") and tid:
                completed_tool_ids.add(str(tid))
                tool_events.append(
                    {
                        "id": str(tid),
                        "tool": data.get("tool"),
                        "state": state,
                        "t_ms": round(elapsed_ms, 1),
                    }
                )
        elif event_name == "done" and isinstance(data, dict):
            done_payload = data
        elif event_name == "error" and isinstance(data, dict):
            error_payload = data

    return {
        "ttft_ms": ttft_ms,
        "tool_calls": len(completed_tool_ids),
        "tool_events": tool_events,
        "done_payload": done_payload or {},
        "error_payload": error_payload,
        "protocol_failed": done_payload is None or error_payload is not None,
    }


async def run_qa_eval(
    suite_path: Path,
    *,
    api_base: str,
    username: str,
    password: str,
    out_path: Path | None,
    timeout: float = 180.0,
) -> dict[str, Any]:
    items = load_suite(suite_path, "qa")
    async with httpx.AsyncClient(base_url=api_base, timeout=timeout) as client:
        headers = await login_token(client, username, password)
        details: list[dict[str, Any]] = []
        ttfts: list[float] = []
        totals: list[float] = []

        for idx, item in enumerate(items, start=1):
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
                    json={"session_id": session_id, "question": item["query"]},
                ) as resp:
                    resp.raise_for_status()
                    async for raw_line in resp.aiter_lines():
                        raw_lines.append(((time.perf_counter() - t0) * 1000, raw_line))
                parsed = parse_sse(raw_lines)
            except httpx.HTTPError as err:
                parsed = {
                    "ttft_ms": None,
                    "tool_calls": 0,
                    "tool_events": [],
                    "done_payload": {},
                    "error_payload": {"code": type(err).__name__, "detail": str(err)},
                    "protocol_failed": True,
                }

            total_ms = round((time.perf_counter() - t0) * 1000, 1)
            totals.append(total_ms)
            if parsed["ttft_ms"] is not None:
                ttfts.append(parsed["ttft_ms"])

            payload = parsed["done_payload"]
            answer = payload.get("answer") or ""
            status = payload.get("status") or ("protocol_error" if parsed["protocol_failed"] else "")
            citations = payload.get("citations") or []
            paragraphs = payload.get("paragraphs") or []
            confidence = payload.get("confidence") or {}

            exp_docs = set(item.get("expected_documents") or [])
            exp_arts = set(item.get("expected_articles") or [])
            cited_docs = {
                c.get("document", {}).get("title")
                for c in citations
                if isinstance(c, dict) and c.get("document")
            }
            cited_arts = {
                c.get("article")
                for c in citations
                if isinstance(c, dict) and c.get("article")
            }

            key_facts = item.get("key_facts") or []
            matched_facts = [kw for kw in key_facts if fact_matches(kw, answer)]
            missing_facts = [kw for kw in key_facts if not fact_matches(kw, answer)]
            fact_ratio = round(len(matched_facts) / len(key_facts), 3) if key_facts else 1.0

            textual_refusal = any(m in answer for m in _REFUSAL_MARKERS)
            structured_refusal = status in ("insufficient_evidence", "refused")

            conf_score = confidence.get("score")
            conf_range = item.get("expected_confidence_range")
            conf_in_range = (
                (conf_range[0] <= conf_score <= conf_range[1])
                if (conf_range and conf_score is not None)
                else None
            )

            row = {
                "id": item["id"],
                "category": item["category"],
                "query": item["query"],
                "should_refuse": bool(item.get("should_refuse", False)),
                "partial_gap": bool(item.get("partial_gap", False)),
                "status": status,
                "protocol_failed": parsed["protocol_failed"],
                "ttft_ms": parsed["ttft_ms"],
                "total_ms": total_ms,
                "tool_calls": parsed["tool_calls"],
                "tool_events": parsed["tool_events"],
                "fact_ratio": fact_ratio,
                "matched_facts": matched_facts,
                "missing_facts": missing_facts,
                "textual_refusal": textual_refusal,
                "structured_refusal": structured_refusal,
                "expected_documents": list(exp_docs),
                "cited_documents": sorted(d for d in cited_docs if d),
                "doc_hit_ratio": round(len(exp_docs & cited_docs) / len(exp_docs), 3) if exp_docs else None,
                "expected_articles": list(exp_arts),
                "cited_articles": sorted(a for a in cited_arts if a),
                "art_hit_ratio": round(len(exp_arts & cited_arts) / len(exp_arts), 3) if exp_arts else None,
                "citation_count": len(citations),
                "citations_brief": [
                    {
                        "number": c.get("number"),
                        "kind": c.get("kind"),
                        "document": (c.get("document") or {}).get("title"),
                        "article": c.get("article"),
                        "validity_status": (c.get("version") or {}).get("validity_status"),
                        "effective_date": (c.get("version") or {}).get("effective_date"),
                    }
                    for c in citations
                ],
                "paragraph_count": len(paragraphs),
                "cited_paragraph_count": sum(1 for p in paragraphs if p.get("citations")),
                "confidence": confidence,
                "expected_confidence_range": conf_range,
                "confidence_in_expected_range": conf_in_range,
                "answer": answer,
            }
            details.append(row)
            print(
                f"[{idx}/{len(items)}] {item['id']} ({item['category']}) "
                f"status={status} facts={len(matched_facts)}/{len(key_facts)} "
                f"cit={len(citations)} conf={conf_score}({confidence.get('level')}) "
                f"in_rng={conf_in_range} tools={parsed['tool_calls']} "
                f"ttft={parsed['ttft_ms']}ms total={total_ms}ms"
            )

    by_cat: dict[str, Any] = {}
    for cat in sorted({r["category"] for r in details}):
        rows = [r for r in details if r["category"] == cat]
        confs = [float(r["confidence"]["score"]) for r in rows if r["confidence"].get("score") is not None]
        by_cat[cat] = {
            "count": len(rows),
            "avg_fact_ratio": round(statistics.mean(r["fact_ratio"] for r in rows), 3),
            "confidence_dist": distribution(confs),
            "conf_in_range_count": sum(1 for r in rows if r["confidence_in_expected_range"] is True),
            "avg_ttft_ms": round(statistics.mean(r["ttft_ms"] for r in rows if r["ttft_ms"] is not None), 1)
            if any(r["ttft_ms"] is not None for r in rows)
            else None,
            "avg_total_ms": round(statistics.mean(r["total_ms"] for r in rows), 1),
            "avg_tool_calls": round(statistics.mean(r["tool_calls"] for r in rows), 2),
        }

    summary = {
        "suite": str(suite_path),
        "total_questions": len(details),
        "protocol_failures": sum(1 for r in details if r["protocol_failed"]),
        "confidence_calibration": {
            "in_expected_range": sum(1 for r in details if r["confidence_in_expected_range"] is True),
            "out_of_expected_range": sum(1 for r in details if r["confidence_in_expected_range"] is False),
            "by_group": {
                "normal_answerable": distribution([
                    float(r["confidence"]["score"]) for r in details
                    if not r["should_refuse"] and not r["partial_gap"] and r["confidence"].get("score") is not None
                ]),
                "partial_gap": distribution([
                    float(r["confidence"]["score"]) for r in details
                    if r["partial_gap"] and r["confidence"].get("score") is not None
                ]),
                "unanswerable_refusal": distribution([
                    float(r["confidence"]["score"]) for r in details
                    if r["should_refuse"] and r["confidence"].get("score") is not None
                ]),
            },
        },
        "latency_ms": {
            "ttft_p50": round(percentile(ttfts, 0.50), 1) if ttfts else None,
            "ttft_p95": round(percentile(ttfts, 0.95), 1) if ttfts else None,
            "total_p50": round(percentile(totals, 0.50), 1),
            "total_p95": round(percentile(totals, 0.95), 1),
        },
        "by_category": by_cat,
        "details": details,
    }

    if out_path:
        out_path.write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    return summary


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("search", "qa"), required=True)
    parser.add_argument("--suite", type=Path, default=Path("eval/finoracle_v2_suite.jsonl"))
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--api-base", default="http://127.0.0.1:8001")
    args = parser.parse_args()

    env = load_dotenv(Path(".env"))
    username = os.environ.get("ADMIN_USERNAME") or env.get("ADMIN_USERNAME") or "admin"
    password = os.environ.get("ADMIN_PASSWORD") or env.get("ADMIN_PASSWORD") or "Admin@123456"

    if args.mode == "search":
        asyncio.run(
            run_search_eval(
                args.suite,
                api_base=args.api_base,
                username=username,
                password=password,
                out_path=args.out,
            )
        )
    else:
        asyncio.run(
            run_qa_eval(
                args.suite,
                api_base=args.api_base,
                username=username,
                password=password,
                out_path=args.out,
            )
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
