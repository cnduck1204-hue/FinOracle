"""FinOracle-Bench 统一评测脚本：支持检索层全量消融（structured-hybrid vs graph-hybrid vs +Reranker）
与端到端问答评测（答案准确率、证据支持率、可信度校准、TTFT / P50 / P95 延迟分布）。

用法：
  cd backend
  uv run python scripts/eval_finoracle_bench.py --mode retrieval --out eval/results_retrieval.json
  uv run python scripts/eval_finoracle_bench.py --mode e2e --limit-per-category 4 --out eval/results_e2e.json
"""

import argparse
import asyncio
import json
import re
import statistics
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.cache.search_cache import SearchCache, get_search_cache
from app.core.config import SearchCacheSettings
from app.db.session import SessionFactory
from app.rag.pipelines import (
    GRAPH_HYBRID_PIPELINE,
    GRAPH_RERANK_PIPELINE,
    STRUCTURED_PIPELINE,
    get_pipeline_registry,
)
from app.schemas.search import SearchRequest
from app.services.search import search


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = (len(ordered) - 1) * p
    lo = int(idx)
    hi = min(lo + 1, len(ordered) - 1)
    frac = idx - lo
    return ordered[lo] * (1 - frac) + ordered[hi] * frac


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


async def run_retrieval_eval(bench_path: Path, out_path: Path | None) -> dict[str, Any]:
    items = [
        q
        for q in load_bench(bench_path)
        if q.get("eval_retrieval", True) and not q.get("should_refuse", False)
    ]
    registry = get_pipeline_registry()
    no_cache = SearchCache(settings=SearchCacheSettings(search_cache_enabled=False))
    live_cache = get_search_cache()
    await live_cache.bump_kb_version()

    pipelines = [STRUCTURED_PIPELINE, GRAPH_HYBRID_PIPELINE, GRAPH_RERANK_PIPELINE]
    report: dict[str, Any] = {
        "question_count": len(items),
        "pipelines": {},
    }

    for pipe in pipelines:
        latencies: list[float] = []
        r5_metrics: list[dict[str, float]] = []
        r8_metrics: list[dict[str, float]] = []
        by_cat: dict[str, list[dict[str, float]]] = defaultdict(list)

        for q in items:
            req = SearchRequest(
                query=q["query"],
                pipeline=pipe,
                top_k=8,
                include_repealed=bool(q.get("include_repealed", False)),
            )
            t0 = time.perf_counter()
            async with SessionFactory() as db:
                res = await search(req, db, registry, cache=no_cache)
            latencies.append((time.perf_counter() - t0) * 1000)

            m5 = _eval_hits(q, res.results, 5)
            m8 = _eval_hits(q, res.results, 8)
            r5_metrics.append(m5)
            r8_metrics.append(m8)
            by_cat[q["category"]].append(m8)

        def avg(rows: list[dict[str, float]], key: str) -> float:
            return round(sum(r[key] for r in rows) / max(1, len(rows)), 4)

        cat_summary = {
            cat: {
                "count": len(rows),
                "doc_recall@8": avg(rows, "doc_recall"),
                "all_docs_hit@8": avg(rows, "all_docs_hit"),
                "multi_doc_hit@8": avg(rows, "multi_doc_hit"),
                "art_recall@8": avg(rows, "art_recall"),
                "mrr@8": avg(rows, "mrr"),
            }
            for cat, rows in by_cat.items()
        }

        report["pipelines"][pipe] = {
            "doc_recall@5": avg(r5_metrics, "doc_recall"),
            "doc_recall@8": avg(r8_metrics, "doc_recall"),
            "all_docs_hit@8": avg(r8_metrics, "all_docs_hit"),
            "art_recall@5": avg(r5_metrics, "art_recall"),
            "art_recall@8": avg(r8_metrics, "art_recall"),
            "mrr@8": avg(r8_metrics, "mrr"),
            "latency_ms": {
                "mean": round(statistics.mean(latencies), 1),
                "p50": round(percentile(latencies, 0.50), 1),
                "p95": round(percentile(latencies, 0.95), 1),
            },
            "by_category": cat_summary,
        }
        print(
            f"[{pipe}] doc_R@8={report['pipelines'][pipe]['doc_recall@8']:.3f} "
            f"art_R@8={report['pipelines'][pipe]['art_recall@8']:.3f} "
            f"MRR@8={report['pipelines'][pipe]['mrr@8']:.3f} "
            f"cross_multi_doc={cat_summary.get('cross_regulation', {}).get('multi_doc_hit@8', 0):.3f} "
            f"P50={report['pipelines'][pipe]['latency_ms']['p50']}ms "
            f"P95={report['pipelines'][pipe]['latency_ms']['p95']}ms"
        )

    # 额外测一次热缓存 P50 / P95（graph-hybrid）
    warm_latencies: list[float] = []
    for q in items[:15]:
        req = SearchRequest(
            query=q["query"],
            pipeline=GRAPH_HYBRID_PIPELINE,
            top_k=8,
            include_repealed=bool(q.get("include_repealed", False)),
        )
        # 预热一次
        async with SessionFactory() as db:
            await search(req, db, registry, cache=live_cache)
        # 测热命中
        t0 = time.perf_counter()
        async with SessionFactory() as db:
            await search(req, db, registry, cache=live_cache)
        warm_latencies.append((time.perf_counter() - t0) * 1000)

    report["warm_cache_graph_hybrid_ms"] = {
        "samples": len(warm_latencies),
        "mean": round(statistics.mean(warm_latencies), 2),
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


def _score_e2e_answer(item: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    answer = payload.get("answer") or ""
    status = payload.get("status") or ""
    citations = payload.get("citations") or []
    confidence = payload.get("confidence") or {}
    should_refuse = bool(item.get("should_refuse", False))

    if should_refuse:
        refused = status in ("refused", "insufficient") or any(
            m in answer for m in _REFUSAL_MARKERS
        )
        return {
            "accurate": refused,
            "refused": refused,
            "has_citations": bool(citations),
            "citation_doc_match": True,
            "confidence_score": confidence.get("score"),
            "confidence_level": confidence.get("level"),
        }

    key_facts = item.get("key_facts") or []
    matched_facts = sum(1 for kw in key_facts if _fact_matches(kw, answer))
    fact_ratio = matched_facts / len(key_facts) if key_facts else 1.0
    # 关键事实命中 >= 50% 且非空答复视为准确（特殊情形：如“百分之十”与“10%”为同义表达）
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
        "accurate": accurate,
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
    limit_per_category: int,
    out_path: Path | None,
    timeout: float = 180.0,
) -> dict[str, Any]:
    all_items = load_bench(bench_path)
    selected: list[dict[str, Any]] = []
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

        for idx, q in enumerate(selected, 1):
            sess = await client.post("/api/v1/chat/sessions", headers=headers)
            sess.raise_for_status()
            session_id = sess.json()["id"]

            t0 = time.perf_counter()
            ttft_ms: float | None = None
            done_payload: dict[str, Any] = {}
            tool_count = 0

            async with client.stream(
                "POST",
                "/api/v1/chat/stream",
                headers=headers,
                json={"session_id": session_id, "question": q["query"]},
            ) as resp:
                resp.raise_for_status()
                event_name = ""
                async for raw_line in resp.aiter_lines():
                    if raw_line.startswith("event:"):
                        event_name = raw_line[6:].strip()
                    elif raw_line.startswith("data:"):
                        data_str = raw_line[5:].strip()
                        if not data_str:
                            continue
                        try:
                            data = json.loads(data_str)
                        except ValueError:
                            continue
                        if event_name == "answer_delta" and ttft_ms is None:
                            ttft_ms = (time.perf_counter() - t0) * 1000
                        elif event_name == "tool" and data.get("state") in (
                            "completed",
                            "failed",
                        ):
                            tool_count += 1
                        elif event_name == "done":
                            done_payload = data

            total_ms = (time.perf_counter() - t0) * 1000
            if ttft_ms is None:
                ttft_ms = total_ms
            ttfts.append(ttft_ms)
            totals.append(total_ms)

            scored = _score_e2e_answer(q, done_payload)
            row = {
                "id": q["id"],
                "category": q["category"],
                "should_refuse": q.get("should_refuse", False),
                "status": done_payload.get("status"),
                "ttft_ms": round(ttft_ms, 1),
                "total_ms": round(total_ms, 1),
                "tool_calls": tool_count,
                **scored,
                "answer_preview": (done_payload.get("answer") or "")[:140],
            }
            results.append(row)
            print(
                f"[{idx}/{len(selected)}] {q['id']} ({q['category']}) "
                f"acc={scored['accurate']} cit={scored.get('citation_count', 0)} "
                f"conf={scored.get('confidence_score')} ttft={row['ttft_ms']}ms total={row['total_ms']}ms"
            )

    answerable = [r for r in results if not r["should_refuse"]]
    refusals = [r for r in results if r["should_refuse"]]
    by_cat: dict[str, dict[str, Any]] = {}
    for cat in sorted({r["category"] for r in results}):
        rows = [r for r in results if r["category"] == cat]
        by_cat[cat] = {
            "count": len(rows),
            "accuracy": round(sum(1 for r in rows if r["accurate"]) / len(rows), 4),
            "avg_ttft_ms": round(statistics.mean(r["ttft_ms"] for r in rows), 1),
            "avg_total_ms": round(statistics.mean(r["total_ms"] for r in rows), 1),
        }

    conf_correct = [
        r["confidence_score"]
        for r in answerable
        if r["accurate"] and r["confidence_score"] is not None
    ]
    conf_refusal = [
        r["confidence_score"] for r in refusals if r["confidence_score"] is not None
    ]

    summary = {
        "total_questions": len(results),
        "overall_accuracy": round(
            sum(1 for r in results if r["accurate"]) / max(1, len(results)), 4
        ),
        "answerable_accuracy": round(
            sum(1 for r in answerable if r["accurate"]) / max(1, len(answerable)), 4
        ),
        "refusal_accuracy": round(
            sum(1 for r in refusals if r["accurate"]) / max(1, len(refusals)), 4
        ),
        "evidence_support_rate": round(
            sum(1 for r in answerable if r["has_citations"]) / max(1, len(answerable)),
            4,
        ),
        "citation_doc_accuracy": round(
            sum(1 for r in answerable if r["citation_doc_match"])
            / max(1, sum(1 for r in answerable if r["has_citations"])),
            4,
        ),
        "confidence_calibration": {
            "mean_correct_answerable": (
                round(statistics.mean(conf_correct), 2) if conf_correct else None
            ),
            "mean_refusal": (
                round(statistics.mean(conf_refusal), 2) if conf_refusal else None
            ),
        },
        "latency_ms": {
            "ttft_p50": round(percentile(ttfts, 0.50), 1),
            "ttft_p95": round(percentile(ttfts, 0.95), 1),
            "total_p50": round(percentile(totals, 0.50), 1),
            "total_p95": round(percentile(totals, 0.95), 1),
        },
        "by_category": by_cat,
        "details": results,
    }
    print("\n=== E2E SUMMARY ===")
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
                limit_per_category=args.limit_per_category,
                out_path=args.out,
                timeout=args.timeout,
            )
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
