"""Offline route ablation. Run from backend: python -m pytest --no-cov -q eval/v2_route.py.

Reuse the study's real ASGI, SQLite, document parser, trace and fail-on-network
fixture. A fresh V2_ROUTE_OUT file optionally keeps the measurements.
"""

import json
import os
import re
from itertools import permutations
from pathlib import Path
from statistics import median, quantiles

import tests.conftest  # noqa: F401 -- before importing app
from app.agent import verified_lookup as lookup
from app.agent.articles import ArticleArguments, article_label, get_article
from eval import study_perf_lab as lab
from eval.study_perf_lab import run as run
from tests.test_chat_api import mock_bridge as mock_bridge
from tests.test_chat_api import session_owner as session_owner
from tests.test_search_api import search as search

# Identical to the original article selector. The status route is unchanged.
_OLD = re.compile(
    r"(?:请)?(?:查询|查阅|列出|显示|给出|提供|问|查)?《([\u3400-\u9fffA-Za-z0-9（）()·、]{2,150})》"
    r"(第[一二三四五六七八九十百千万零〇0-9]{1,8}条(?:之[一二三四五六七八九十0-9]{1,3})?)(?:的)?(?:原文|全文|内容|规定了什么|是怎么规定的|怎么规定的|具体内容是什么|原文是什么)?[。？?]?"
)
_WILDCARD = re.compile(
    _OLD.pattern[: _OLD.pattern.index("《")]
    + "《(.{2,150})》"
    + _OLD.pattern.split("》", 1)[1]
)
QUESTION = f"请列出《{lab.DOC}》{'、'.join(lab.LABELS)}的原文。"
NEGATIVES = (
    "《甲办法》第一条与《乙办法》第二条原文",
    "《甲办法》2020版和《甲办法》第二条原文",
    "《甲办法》第一条是否有效？再给《乙办法》第二条原文",
    "《甲办法《乙办法》第五条原文",
    "《甲办法》第一条与第二条",
    "《甲办法》第一条、第二条全文和例外",
    "《甲办法》第一条、第1条原文",
    "《甲办法》第一条和第三条分别规定了什么？",
    "《甲办法》第九条有何要求？",
    "《甲办法》第一条、第九条的时效如何？",
    "《甲办法》第六条原文与上版有什么区别？",
)


def eligibility():
    rows = [
        json.loads(s)
        for s in Path(__file__).with_name("questions.jsonl").read_text().splitlines()
    ]
    article = [r for r in rows if r["type"] == "article"]
    for row in article:
        match = lookup.exact_request(row["query"])
        assert isinstance(match, ArticleArguments) and match.article == article_label(
            row["label"]
        )
    assert not any(
        lookup.exact_request(r["query"]) for r in rows if r["type"] != "article"
    )
    results = {}
    for arm, parse in [
        ("old", _OLD.fullmatch),
        ("wildcard", _WILDCARD.fullmatch),
        ("balanced", lookup.exact_request),
    ]:
        hits = [r["query"] for r in article if parse(r["query"])]
        results[arm] = {
            "hits": len(hits),
            "unique_hits": len(set(hits)),
            "negative_hits": [q for q in NEGATIVES if parse(q)],
        }
    assert [r["hits"] for r in results.values()] == [26, 37, 37]
    assert [len(r["negative_hits"]) for r in results.values()] == [0, 4, 0]
    return {
        "article": len(article),
        "other": len(rows) - len(article),
        "negative": len(NEGATIVES),
        "arms": results,
    }


async def sequential(requests, document_ids, session, context):
    return [
        await get_article(item, document_ids, session, context) for item in requests
    ]


def summary(rows):
    out = {}
    for key in (
        "paragraph",
        "verified",
        "total",
        "sql",
        "model_steps",
        "tool_steps",
        "checkpoint_count",
        "tool_ms",
    ):
        values = [row[key] for row in rows if row[key] is not None]
        out[key] = (
            None
            if not values
            else {
                "p50": round(median(values), 3),
                "p95": round(quantiles(values, n=20, method="inclusive")[-1], 3),
            }
        )
    return out


def test_route_ablation(run, monkeypatch):
    assert not _OLD.fullmatch(QUESTION) and lookup.exact_request(QUESTION)
    monkeypatch.setattr(lab, "LONG", QUESTION)
    arms = ("bridge", "serial", "batch")
    samples = {arm: [] for arm in arms}
    # One excluded warm-up per arm; six permutations repeated four times.
    for rep, order in enumerate([arms] + list(permutations(arms)) * 4):
        for arm in order:
            with monkeypatch.context() as isolated:
                if arm == "bridge":
                    isolated.setattr(lookup, "exact_request", _OLD.fullmatch)
                elif arm == "serial":
                    isolated.setattr(lookup, "get_basis_articles", sequential)
                row, _ = run("long", "S", rep)
            assert len(row["steps"]) == (2 if arm == "bridge" else 0)
            assert len(row["tools"]) == (4 if arm == "bridge" else 1)
            assert (row["verified"] is None) == (arm == "bridge")
            assert row["citations"] == lab.LABELS and row["status"] == "answered"
            if rep:
                samples[arm].append(
                    {
                        "rep": rep,
                        "paragraph": row["paragraph"],
                        "verified": row["verified"],
                        "total": row["total"],
                        "sql": row["sql"],
                        "model_steps": len(row["steps"]),
                        "tool_steps": len(row["tools"]),
                        "checkpoint_count": len(row["cp"]),
                        "tool_ms": round(sum(row["tools"]), 3),
                    }
                )
    results = {arm: summary(values) for arm, values in samples.items()}
    assert results["batch"]["sql"]["p50"] < results["serial"]["sql"]["p50"]
    report = {
        "question": QUESTION,
        "eligibility": eligibility(),
        "per_arm_n": len(samples["bridge"]),
        "real_model_calls": 0,
        "summary": results,
        "samples": samples,
    }
    if path := os.environ.get("V2_ROUTE_OUT"):
        with Path(path).open("x", encoding="utf8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
            f.write("\n")
