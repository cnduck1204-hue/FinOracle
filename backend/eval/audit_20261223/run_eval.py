"""FinOracle independent automated evaluation runner (audit_20261223).

Supports:
  --mode search   : 3-way retrieval benchmark (structured-hybrid, graph-hybrid, graph-hybrid-rerank)
                    with counterbalanced order rotation, stage-timing log capture, resume, and
                    first-attempt failure preservation.
  --mode qa       : 100-question end-to-end SSE QA benchmark via POST /api/v1/chat/stream,
                    with independent sessions (except multi_turn groups), full SSE preservation,
                    strict TTFT / first_paragraph / total latency tracking, resume, and
                    first-attempt failure preservation.

Reads credentials from backend/.env or environment variables. Never prints secrets.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

EVAL_DIR = Path(__file__).resolve().parent
BACKEND_DIR = EVAL_DIR.parent.parent
REPO_DIR = BACKEND_DIR.parent

PIPELINES: tuple[tuple[str, bool], ...] = (
    ("structured-hybrid", False),
    ("graph-hybrid", False),
    ("graph-hybrid-rerank", True),
)

SEARCH_LOG_RE = re.compile(
    r"search_completed:\s+pipeline=(\S+)\s+cache_hit=(\S+)\s+embed_cache=(\S+)\s+"
    r"versions=(\d+)\s+hits=(\d+)\s+embed_ms=([\d.]+)\s+dense_ms=([\d.]+)\s+"
    r"keyword_ms=([\d.]+)\s+graph_expand_ms=([\d.]+)\s+rerank_ms=([\d.]+)\s+"
    r"retrieval_ms=([\d.]+)\s+total_ms=([\d.]+)"
)


def load_dotenv(env_path: Path) -> dict[str, str]:
    vals: dict[str, str] = {}
    if not env_path.exists():
        return vals
    for line in env_path.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        vals[k.strip()] = v.strip().strip('"').strip("'")
    return vals


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def append_jsonl(path: Path, row: dict[str, Any]) -> None:
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
        f.flush()


class AuthSession:
    def __init__(self, client: httpx.AsyncClient, username: str, password: str) -> None:
        self.client = client
        self.username = username
        self.password = password
        self.access_token: str | None = None
        self.refresh_token: str | None = None
        self.obtained_at: float = 0.0

    async def login(self) -> None:
        r = await self.client.post(
            "/api/v1/auth/login",
            json={"identifier": self.username, "password": self.password},
        )
        r.raise_for_status()
        data = r.json()
        self.access_token = data["access_token"]
        self.refresh_token = data.get("refresh_token")
        self.obtained_at = time.monotonic()

    async def ensure_headers(self, force_refresh: bool = False) -> dict[str, str]:
        if self.access_token is None or force_refresh or (time.monotonic() - self.obtained_at > 1200):
            if self.refresh_token and not force_refresh:
                try:
                    r = await self.client.post(
                        "/api/v1/auth/refresh",
                        json={"refresh_token": self.refresh_token},
                    )
                    if r.status_code == 200:
                        data = r.json()
                        self.access_token = data["access_token"]
                        self.refresh_token = data.get("refresh_token")
                        self.obtained_at = time.monotonic()
                        return {"Authorization": f"Bearer {self.access_token}"}
                except httpx.HTTPError:
                    pass
            await self.login()
        return {"Authorization": f"Bearer {self.access_token}"}


def get_api_search_logs_since(since_iso: str) -> list[dict[str, Any]]:
    """Read search_completed lines emitted by finoracle api container since timestamp."""
    try:
        proc = subprocess.run(
            ["docker", "compose", "logs", "--no-color", "--since", since_iso, "api"],
            cwd=str(REPO_DIR),
            capture_output=True,
            text=True,
            timeout=10,
        )
        out = proc.stdout or ""
    except Exception:
        return []
    parsed = []
    for line in out.splitlines():
        m = SEARCH_LOG_RE.search(line)
        if m:
            parsed.append(
                {
                    "pipeline": m.group(1),
                    "cache_hit": m.group(2) == "true",
                    "embed_cache": m.group(3) == "true",
                    "versions": int(m.group(4)),
                    "hits": int(m.group(5)),
                    "embed_ms": float(m.group(6)),
                    "dense_ms": float(m.group(7)),
                    "keyword_ms": float(m.group(8)),
                    "graph_expand_ms": float(m.group(9)),
                    "rerank_ms": float(m.group(10)),
                    "retrieval_ms": float(m.group(11)),
                    "server_total_ms": float(m.group(12)),
                }
            )
    return parsed


def verify_freeze_manifest() -> None:
    manifest_path = EVAL_DIR / "dataset_freeze_manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(f"Missing freeze manifest: {manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for fname, expected_hash in manifest["files_sha256"].items():
        actual_hash = hashlib.sha256((EVAL_DIR / fname).read_bytes()).hexdigest()
        if actual_hash != expected_hash:
            raise RuntimeError(f"Frozen dataset modified! {fname}: expected {expected_hash}, got {actual_hash}")


async def run_search(
    *,
    api_base: str,
    username: str,
    password: str,
    top_k: int,
    delay_s: float,
    resume: bool,
) -> None:
    verify_freeze_manifest()
    items = load_jsonl(EVAL_DIR / "retrieval_eval_set.jsonl")
    raw_jsonl = EVAL_DIR / "retrieval_raw_results.jsonl"

    done_keys: set[tuple[str, str]] = set()
    existing_rows: list[dict[str, Any]] = []
    if resume and raw_jsonl.exists():
        existing_rows = load_jsonl(raw_jsonl)
        for r in existing_rows:
            done_keys.add((r["question_id"], r["pipeline"]))
        print(f"Resuming search eval: {len(done_keys)} / {len(items) * len(PIPELINES)} already completed.")
    elif not resume and raw_jsonl.exists():
        raise FileExistsError(f"{raw_jsonl} already exists; pass --resume or move it aside to avoid overwriting.")

    # Track API log cursor by capturing full count before starting
    start_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")

    async with httpx.AsyncClient(base_url=api_base, timeout=60.0, trust_env=False) as client:
        auth = AuthSession(client, username, password)
        await auth.login()

        log_cursor = len(get_api_search_logs_since(start_iso))

        for i, item in enumerate(items):
            # Counterbalanced rotation controls L1 embedding cache & execution-order bias
            rot = i % len(PIPELINES)
            order = PIPELINES[rot:] + PIPELINES[:rot]

            for pos, (pipe_name, use_rerank) in enumerate(order):
                qid = item["question_id"]
                if (qid, pipe_name) in done_keys:
                    continue

                body: dict[str, Any] = {
                    "query": item["query"],
                    "pipeline": pipe_name,
                    "top_k": top_k,
                    "rerank": use_rerank,
                }
                if item.get("search_params"):
                    body.update(item["search_params"])

                headers = await auth.ensure_headers()
                req_start_utc = datetime.now(timezone.utc).isoformat()
                t0 = time.perf_counter()
                status_code: int | None = None
                err_info: dict[str, Any] | None = None
                resp_json: dict[str, Any] | None = None
                server_log: dict[str, Any] | None = None

                try:
                    resp = await client.post("/api/v1/search", headers=headers, json=body)
                    if resp.status_code == 401:
                        headers = await auth.ensure_headers(force_refresh=True)
                        resp = await client.post("/api/v1/search", headers=headers, json=body)
                    status_code = resp.status_code
                    if resp.status_code == 200:
                        resp_json = resp.json()
                    else:
                        err_info = {"status_code": resp.status_code, "body": resp.text[:500]}
                except httpx.HTTPError as exc:
                    err_info = {"type": type(exc).__name__, "message": str(exc)[:500]}

                client_ms = round((time.perf_counter() - t0) * 1000, 2)

                # Grab exact matching server log entry
                await asyncio.sleep(0.02)
                logs_now = get_api_search_logs_since(start_iso)
                if len(logs_now) > log_cursor:
                    candidate_logs = logs_now[log_cursor:]
                    matched = [lg for lg in candidate_logs if lg["pipeline"] == pipe_name]
                    if matched:
                        server_log = matched[-1]
                    log_cursor = len(logs_now)

                compact_results = []
                if resp_json is not None:
                    for rank, res in enumerate(resp_json.get("results") or [], start=1):
                        compact_results.append(
                            {
                                "rank": rank,
                                "chunk_id": res["chunk_id"],
                                "score": res["score"],
                                "dense_rank": res.get("dense_rank"),
                                "dense_score": res.get("dense_score"),
                                "keyword_rank": res.get("keyword_rank"),
                                "keyword_score": res.get("keyword_score"),
                                "graph_rank": res.get("graph_rank"),
                                "graph_score": res.get("graph_score"),
                                "rerank_rank": res.get("rerank_rank"),
                                "rerank_score": res.get("rerank_score"),
                                "rerank_score_domain": res.get("rerank_score_domain"),
                                "retrieval_source": res.get("retrieval_source"),
                                "relation_type": res.get("relation_type"),
                                "seed_chunk_id": res.get("seed_chunk_id"),
                                "document_id": res["document"]["id"],
                                "document_title": res["document"]["title"],
                                "version_id": res["version"]["id"],
                                "document_number": res["version"].get("document_number"),
                                "validity_status": res["version"]["validity_status"],
                                "effective_date": res["version"].get("effective_date"),
                                "expiry_date": res["version"].get("expiry_date"),
                                "article": res.get("article"),
                                "chapter": res.get("chapter"),
                                "page_start": res.get("page_start"),
                                "confidence": res.get("confidence"),
                                "temporal_note": res.get("temporal_note"),
                                "content_snippet": (res.get("content") or "")[:300],
                            }
                        )

                record = {
                    "question_id": qid,
                    "category": item["category"],
                    "difficulty": item["difficulty"],
                    "pipeline": pipe_name,
                    "rerank_flag": use_rerank,
                    "execution_position_in_query": pos,  # 0=first (cold embed), 1=second, 2=third
                    "rotation_index": rot,
                    "top_k": top_k,
                    "search_params": item.get("search_params") or {},
                    "request_timestamp": req_start_utc,
                    "http_status": status_code,
                    "success": status_code == 200 and err_info is None,
                    "client_latency_ms": client_ms,
                    "server_timing": server_log,
                    "first_attempt_error": err_info,
                    "result_count": len(compact_results),
                    "coverage": resp_json.get("coverage") if resp_json else None,
                    "results": compact_results,
                }
                append_jsonl(raw_jsonl, record)
                existing_rows.append(record)
                done_keys.add((qid, pipe_name))

                if (len(existing_rows) % 15 == 0) or err_info is not None:
                    em_c = server_log["embed_cache"] if server_log else None
                    rr_ms = server_log["rerank_ms"] if server_log else None
                    print(
                        f"[{len(existing_rows)}/{len(items)*3}] {qid} {pipe_name} pos={pos} "
                        f"ok={record['success']} hits={record['result_count']} "
                        f"ms={client_ms} embed_cache={em_c} rerank_ms={rr_ms}"
                    )
                if delay_s > 0:
                    await asyncio.sleep(delay_s)

    # Split into per-pipeline raw JSON files as well
    for pipe_name, use_rerank in PIPELINES:
        rows = sorted(
            [r for r in existing_rows if r["pipeline"] == pipe_name],
            key=lambda x: x["question_id"],
        )
        slug = pipe_name.replace("-", "_")
        out_p = EVAL_DIR / f"retrieval_raw_{slug}.json"
        out_p.write_text(
            json.dumps(
                {
                    "pipeline": pipe_name,
                    "rerank_flag": use_rerank,
                    "top_k": top_k,
                    "as_of": "2026-12-23",
                    "execution_policy": "counterbalanced_latin_square_rotation",
                    "count": len(rows),
                    "results": rows,
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
    print(f"DONE search eval: {len(existing_rows)} total records saved to {EVAL_DIR}")


def parse_qa_sse_events(raw_events: list[dict[str, Any]]) -> dict[str, Any]:
    ttft_ms: float | None = None  # first non-empty visible answer_delta OR first paragraph
    first_delta_ms: float | None = None  # strictly first non-empty answer_delta
    first_paragraph_ms: float | None = None  # strictly first formal committed paragraph
    done_ms: float | None = None
    done_payload: dict[str, Any] | None = None
    error_payload: dict[str, Any] | None = None
    turn_payload: dict[str, Any] | None = None
    tool_events: list[dict[str, Any]] = []
    model_events: list[dict[str, Any]] = []
    delta_chunks: list[str] = []
    paragraphs: list[dict[str, Any]] = []
    has_card_preview = False

    for ev in raw_events:
        ename = ev["event"]
        t_ms = ev["t_ms"]
        data = ev["data"]
        if ename == "turn" and isinstance(data, dict):
            turn_payload = data
        elif ename == "answer_delta" and isinstance(data, dict):
            txt = data.get("text")
            if isinstance(txt, str) and txt:
                delta_chunks.append(txt)
                if txt.strip():
                    if first_delta_ms is None:
                        first_delta_ms = t_ms
                    if ttft_ms is None:
                        ttft_ms = t_ms
        elif ename == "paragraph" and isinstance(data, dict):
            paragraphs.append(data)
            if first_paragraph_ms is None:
                first_paragraph_ms = t_ms
            if ttft_ms is None and (data.get("text") or "").strip():
                ttft_ms = t_ms
        elif ename == "card_placeholder" or ename == "tool_preview":
            has_card_preview = True
        elif ename == "tool" and isinstance(data, dict):
            tool_events.append({"t_ms": t_ms, **data})
        elif ename == "model" and isinstance(data, dict):
            model_events.append({"t_ms": t_ms, **data})
        elif ename == "done" and isinstance(data, dict):
            done_ms = t_ms
            done_payload = data
        elif ename == "error" and isinstance(data, dict):
            error_payload = data

    completed_tool_ids = {
        str(te["id"]) for te in tool_events if te.get("state") in ("completed", "failed", "interrupted") and te.get("id")
    }
    return {
        "turn_payload": turn_payload,
        "ttft_ms": ttft_ms,
        "first_delta_ms": first_delta_ms,
        "first_paragraph_ms": first_paragraph_ms,
        "done_ms": done_ms,
        "done_payload": done_payload,
        "error_payload": error_payload,
        "streamed_draft_text": "".join(delta_chunks),
        "paragraphs": paragraphs,
        "tool_events": tool_events,
        "model_events": model_events,
        "tool_call_count": len(completed_tool_ids),
        "has_card_preview": has_card_preview,
        "protocol_failed": done_payload is None or error_payload is not None,
    }


async def run_qa(
    *,
    api_base: str,
    username: str,
    password: str,
    timeout_s: float,
    delay_s: float,
    resume: bool,
    recommended_pipeline: str,
) -> None:
    verify_freeze_manifest()
    items = load_jsonl(EVAL_DIR / "qa_eval_set.jsonl")
    raw_jsonl = EVAL_DIR / "qa_raw_results.jsonl"

    done_ids: set[str] = set()
    group_sessions: dict[str, str] = {}
    if resume and raw_jsonl.exists():
        for r in load_jsonl(raw_jsonl):
            done_ids.add(r["question_id"])
            if r.get("conversation_group") and r.get("session_id"):
                group_sessions[r["conversation_group"]] = r["session_id"]
        print(f"Resuming QA eval: {len(done_ids)} / {len(items)} already completed.")
    elif not resume and raw_jsonl.exists():
        raise FileExistsError(f"{raw_jsonl} already exists; pass --resume or move it aside to avoid overwriting.")

    # Preserve ordering so multi_turn groups execute in turn_index sequence
    async with httpx.AsyncClient(base_url=api_base, timeout=timeout_s, trust_env=False) as client:
        auth = AuthSession(client, username, password)
        await auth.login()

        for idx, item in enumerate(items, start=1):
            qid = item["question_id"]
            if qid in done_ids:
                continue

            headers = await auth.ensure_headers()
            grp = item.get("conversation_group")
            if grp and grp in group_sessions:
                session_id = group_sessions[grp]
            else:
                sr = await client.post("/api/v1/chat/sessions", headers=headers)
                if sr.status_code == 401:
                    headers = await auth.ensure_headers(force_refresh=True)
                    sr = await client.post("/api/v1/chat/sessions", headers=headers)
                sr.raise_for_status()
                session_id = sr.json()["id"]
                if grp:
                    group_sessions[grp] = session_id

            stream_headers = {**headers, "X-Answer-Delivery": "preview-v2"}
            req_ts = datetime.now(timezone.utc).isoformat()
            t0 = time.perf_counter()
            raw_events: list[dict[str, Any]] = []
            http_status: int | None = None
            first_error: dict[str, Any] | None = None

            try:
                async with client.stream(
                    "POST",
                    "/api/v1/chat/stream",
                    headers=stream_headers,
                    json={"session_id": session_id, "question": item["question"]},
                ) as resp:
                    http_status = resp.status_code
                    if resp.status_code == 401:
                        # Auth refresh is maintenance, not selective retry
                        headers = await auth.ensure_headers(force_refresh=True)
                        stream_headers = {**headers, "X-Answer-Delivery": "preview-v2"}
                        async with client.stream(
                            "POST",
                            "/api/v1/chat/stream",
                            headers=stream_headers,
                            json={"session_id": session_id, "question": item["question"]},
                        ) as resp2:
                            http_status = resp2.status_code
                            resp2.raise_for_status()
                            event_name = ""
                            data_lines: list[str] = []
                            async for raw_line in resp2.aiter_lines():
                                elapsed = round((time.perf_counter() - t0) * 1000, 1)
                                line = raw_line.rstrip("\r\n")
                                if not line:
                                    if event_name or data_lines:
                                        payload_str = "\n".join(data_lines)
                                        try:
                                            data_obj = json.loads(payload_str)
                                        except ValueError:
                                            data_obj = payload_str
                                        raw_events.append({"event": event_name or "message", "t_ms": elapsed, "data": data_obj})
                                        event_name = ""
                                        data_lines = []
                                    continue
                                if line.startswith("event:"):
                                    event_name = line[6:].strip()
                                elif line.startswith("data:"):
                                    data_lines.append(line[5:].lstrip())
                    else:
                        resp.raise_for_status()
                        event_name = ""
                        data_lines = []
                        async for raw_line in resp.aiter_lines():
                            elapsed = round((time.perf_counter() - t0) * 1000, 1)
                            line = raw_line.rstrip("\r\n")
                            if not line:
                                if event_name or data_lines:
                                    payload_str = "\n".join(data_lines)
                                    try:
                                        data_obj = json.loads(payload_str)
                                    except ValueError:
                                        data_obj = payload_str
                                    raw_events.append({"event": event_name or "message", "t_ms": elapsed, "data": data_obj})
                                    event_name = ""
                                    data_lines = []
                                continue
                            if line.startswith("event:"):
                                event_name = line[6:].strip()
                            elif line.startswith("data:"):
                                data_lines.append(line[5:].lstrip())
                        # Flush trailing event if stream closed without blank line
                        if event_name or data_lines:
                            elapsed = round((time.perf_counter() - t0) * 1000, 1)
                            payload_str = "\n".join(data_lines)
                            try:
                                data_obj = json.loads(payload_str)
                            except ValueError:
                                data_obj = payload_str
                            raw_events.append({"event": event_name or "message", "t_ms": elapsed, "data": data_obj})
            except httpx.HTTPError as exc:
                first_error = {"type": type(exc).__name__, "message": str(exc)[:500]}

            total_ms = round((time.perf_counter() - t0) * 1000, 1)
            parsed = parse_qa_sse_events(raw_events)
            done = parsed["done_payload"] or {}
            if first_error is None and parsed["error_payload"] is not None:
                first_error = parsed["error_payload"]

            row = {
                "question_id": qid,
                "category": item["category"],
                "difficulty": item["difficulty"],
                "conversation_group": grp,
                "turn_index": item.get("turn_index"),
                "session_id": session_id,
                "turn_id": (parsed["turn_payload"] or {}).get("turn_id"),
                "configured_chat_pipeline": recommended_pipeline,
                "request_timestamp": req_ts,
                "http_status": http_status,
                "success": (not parsed["protocol_failed"]) and first_error is None,
                "protocol_failed": parsed["protocol_failed"],
                "first_attempt_error": first_error,
                "ttft_ms": parsed["ttft_ms"],
                "first_delta_ms": parsed["first_delta_ms"],
                "first_paragraph_ms": parsed["first_paragraph_ms"],
                "done_ms": parsed["done_ms"],
                "total_ms": total_ms,
                "status": done.get("status") or ("protocol_error" if parsed["protocol_failed"] else ""),
                "answer": done.get("answer") or "",
                "citations": done.get("citations") or [],
                "evidence_review": done.get("evidence_review"),
                "verified": done.get("verified"),
                "checks": done.get("checks"),
                "as_of_response": done.get("as_of"),
                "tool_call_count": parsed["tool_call_count"],
                "tool_events": parsed["tool_events"],
                "model_events": parsed["model_events"],
                "paragraphs_count": len(parsed["paragraphs"]),
                "streamed_draft_length": len(parsed["streamed_draft_text"]),
                "raw_sse_events": raw_events,
            }
            append_jsonl(raw_jsonl, row)
            done_ids.add(qid)
            rev_state = (row["evidence_review"] or {}).get("state")
            print(
                f"[{idx}/{len(items)}] {qid} ({item['category']}/{item['difficulty']}) "
                f"ok={row['success']} status={row['status']} cit={len(row['citations'])} "
                f"rev={rev_state} tools={row['tool_call_count']} "
                f"ttft={row['ttft_ms']}ms p1={row['first_paragraph_ms']}ms total={total_ms}ms"
            )
            if delay_s > 0:
                await asyncio.sleep(delay_s)

    print(f"DONE QA eval: {len(done_ids)}/{len(items)} saved to {raw_jsonl}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("search", "qa"), required=True)
    parser.add_argument("--api-base", default="http://127.0.0.1:8001")
    parser.add_argument("--top-k", type=int, default=10)
    parser.add_argument("--delay", type=float, default=0.05)
    parser.add_argument("--timeout", type=float, default=120.0)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--pipeline-label", default="graph-hybrid")
    args = parser.parse_args()

    env = load_dotenv(BACKEND_DIR / ".env")
    username = os.environ.get("ADMIN_USERNAME") or env.get("ADMIN_USERNAME") or ""
    password = os.environ.get("ADMIN_PASSWORD") or env.get("ADMIN_PASSWORD") or ""
    if not username or not password:
        raise RuntimeError("Missing ADMIN_USERNAME / ADMIN_PASSWORD in environment or backend/.env")

    if args.mode == "search":
        asyncio.run(
            run_search(
                api_base=args.api_base,
                username=username,
                password=password,
                top_k=args.top_k,
                delay_s=args.delay,
                resume=args.resume,
            )
        )
    else:
        asyncio.run(
            run_qa(
                api_base=args.api_base,
                username=username,
                password=password,
                timeout_s=args.timeout,
                delay_s=args.delay,
                resume=args.resume,
                recommended_pipeline=args.pipeline_label,
            )
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
