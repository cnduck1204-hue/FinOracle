"""Measure first relevant rank on the supplemental terminology set."""

import asyncio
import json
import os

import httpx
from run_eval import (
    BACKEND_DIR,
    EVAL_DIR,
    PIPELINES,
    AuthSession,
    load_dotenv,
    load_jsonl,
)


async def main():
    env = load_dotenv(BACKEND_DIR / ".env") | os.environ
    items = load_jsonl(EVAL_DIR / "generalization_retrieval_20.jsonl")
    report = {}
    async with httpx.AsyncClient(
        base_url="http://127.0.0.1:8001", timeout=60, trust_env=False
    ) as client:
        auth = AuthSession(client, env["ADMIN_USERNAME"], env["ADMIN_PASSWORD"])
        await auth.login()
        for pipeline, rerank in PIPELINES:
            ranks = {}
            for item in items:
                response = await client.post(
                    "/api/v1/search",
                    headers=await auth.ensure_headers(),
                    json={
                        "query": item["query"],
                        "pipeline": pipeline,
                        "top_k": 10,
                        "rerank": rerank,
                    },
                )
                response.raise_for_status()
                results = response.json()["results"]
                ranks[item["question_id"]] = next(
                    (
                        i
                        for i, hit in enumerate(results, 1)
                        if hit["chunk_id"] in item["gold_chunk_ids"]
                    ),
                    None,
                )
            report[pipeline] = {
                **{
                    f"hit@{k}": sum(bool(r and r <= k) for r in ranks.values())
                    / len(items)
                    for k in (1, 3, 5, 10)
                },
                "mrr@10": sum(1 / r for r in ranks.values() if r) / len(items),
                "ranks": ranks,
            }
    print(json.dumps(report, ensure_ascii=False))
    (EVAL_DIR / "generalization_results.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    asyncio.run(main())
