"""Only experimental network exit. Run `python -m eval.study_live` offline by default.

A local append-only journal lives with this study, not in the application. flock
is for processes on the same Mac, not a distributed budget service.
"""

import argparse
import fcntl
import hashlib
import json
import os
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

import httpx

ROOT = Path(__file__).resolve().parents[2]
BOOK = ROOT / "docs/finoracle-study/requests.jsonl"
LIMIT = 400
# Independent phase limits, no rollover. The coordinator alone operates this file.
PLAN = dict(baseline=60, visual=90, latency=100, match=60, joint=60, reserve=30)


def compact(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


@contextmanager
def journal(path):
    # Never recreate a missing ledger. A torn write, invalid count or phase fails closed.
    with path.open("r+", encoding="utf8") as book:
        fcntl.flock(book, fcntl.LOCK_EX)
        entries = []
        for line in book:
            if not line.endswith("\n"):
                raise ValueError("partial journal record")
            data = json.loads(line)
            if data["event"] == "reserve" and data["n"] == len(entries) + 1:
                entries.append(data)
            elif data["event"] == "finish" and 1 <= data["n"] <= len(entries):
                entry = entries[data["n"] - 1]
                if entry["state"] != "pending":
                    raise ValueError("duplicate finish")
                entry.update(data["result"])
            else:
                raise ValueError("journal sequence error")
        book.seek(0, 2)

        def append(row):
            book.write(compact(row) + "\n")
            book.flush()
            os.fsync(book.fileno())

        yield entries, append


def reserve(path, meta):
    with journal(path) as (rows, append):
        phase = meta["phase"]
        if (
            len(rows) >= LIMIT
            or sum(r["phase"] == phase for r in rows) >= PLAN[phase]
            or any(r["experiment"] == meta["experiment"] for r in rows)
        ):
            raise RuntimeError("limit reached or duplicate experiment")
        n = len(rows) + 1
        append(
            dict(
                meta,
                n=n,
                left=LIMIT - n,
                event="reserve",
                state="pending",
                start=datetime.now(UTC).isoformat(),
            )
        )
        return n


def finish(path, n, **result):
    with journal(path) as (rows, append):
        if not 1 <= n <= len(rows) or rows[n - 1]["state"] != "pending":
            raise ValueError("unknown or completed request")
        append(dict(event="finish", n=n, result=result))


def _race(args):
    path, i = args
    try:
        reserve(path, dict(phase="joint", experiment=str(i)))
        return 1
    except RuntimeError:
        return 0


def check():
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "mock"
        path.touch()
        for i in range(397):
            phase = next(
                p
                for p in PLAN
                if i < sum(list(PLAN.values())[: list(PLAN).index(p) + 1])
            )
            # Leave the last three slots in joint, not reserve.
            if 310 <= i < 367:
                phase = "joint"
            elif i >= 367:
                phase = "reserve"
            n = reserve(path, dict(phase=phase, experiment=f"mock{i}"))
        finish(path, n, state="timeout")
        with ProcessPoolExecutor(6) as pool:
            assert sum(pool.map(_race, [(path, i) for i in range(24)])) == 3
        with journal(path) as (rows, _):
            assert len(rows) == 400 and rows[396]["state"] == "timeout"
        assert not _race((path, 99))
        with path.open("a") as f:
            f.write("{")
        try:
            _race((path, 100))
        except ValueError:
            print(
                "mock: 397+24 parallel attempts -> 400; timeout retained; torn tail blocked"
            )
        else:
            raise AssertionError("failed open")


def stream(client, endpoint, key, body, meta):
    request = client.build_request(
        "POST",
        endpoint,
        content=body,
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
    )
    result = dict(
        state="interrupted",
        first_content_ms=None,
        first_delta_ms=None,
        finish_reason=None,
        usage=None,
        events=[],
        text="",
    )
    proposed = {}
    n = reserve(BOOK, meta)
    started = perf_counter()

    def ms():
        return round(1000 * (perf_counter() - started), 2)

    try:
        response = client.send(request, stream=True, follow_redirects=False)
        try:
            result.update(headers_ms=ms(), http=response.status_code)
            response.raise_for_status()
            for line in response.iter_lines():
                if not line.startswith("data:"):
                    continue
                raw = line[5:].strip()
                if raw == "[DONE]":
                    result["state"] = (
                        "ok"
                        if result["usage"] and result["finish_reason"]
                        else "incomplete"
                    )
                    break
                chunk = json.loads(raw)
                if chunk.get("usage"):
                    result["usage"] = {
                        k: v
                        for k, v in chunk["usage"].items()
                        if k.endswith("_tokens") and isinstance(v, int)
                    }
                if not chunk.get("choices"):
                    continue
                result.setdefault("served_model", chunk.get("model"))
                choice = chunk["choices"][0]
                delta = choice.get("delta") or {}
                if result["first_delta_ms"] is None and any(
                    delta.get(k) for k in ("content", "reasoning_content", "tool_calls")
                ):
                    result["first_delta_ms"] = ms()
                if choice.get("finish_reason"):
                    result["finish_reason"] = choice["finish_reason"]
                if delta.get("tool_calls"):
                    result["tool_requested"] = True  # never auto-execute
                    for call in delta["tool_calls"]:
                        fn = call.get("function") or {}
                        pair = proposed.setdefault(call["index"], ["", ""])
                        pair[0] += fn.get("name") or ""
                        pair[1] += fn.get("arguments") or ""
                text = delta.get("content") or ""
                if text:
                    if text.strip() and result["first_content_ms"] is None:
                        result["first_content_ms"] = ms()
                    result["text"] += text
                    result["events"].append([len(result["text"]), ms()])
        finally:
            response.close()
    except Exception as exc:
        result["state"] = type(exc).__name__  # never log transport details or secrets
    finally:
        finish(BOOK, n, **result, total_ms=ms())
    print(
        n,
        meta["experiment"],
        result["state"],
        result["finish_reason"],
        result["usage"],
        flush=True,
    )
    if result["state"] != "ok":
        raise SystemExit("stopped: failed or incomplete stream; reservation retained")

    return result, proposed


def main():
    from eval.study_panel import panel, payload

    parser = argparse.ArgumentParser()
    parser.add_argument("--send", choices=["baseline", "visual", "latency", "joint"])
    parser.add_argument("cases", nargs="*", help="QID:arm:replicate")
    args = parser.parse_args()
    if not args.send:
        check()
        for q in panel():
            for arm in "ABCD":
                payload(q, arm)
        print("offline fixtures OK; no network")
        return
    from app.core.config import GraphLlmSettings

    s = GraphLlmSettings()
    if not s.deepseek_api_key or s.chat_base_url not in (
        "https://api.deepseek.com",
        "https://api.deepseek.com/v1",
    ):
        raise SystemExit("configured official endpoint required")
    # HTTPX default transport has zero retries; fresh client per request. No SDK,
    # app, redirects, auth negotiation, tools, judge, background job or fallback.
    for case in args.cases:
        q, arm, rep = case.split(":")
        if q not in panel() or arm not in list("ABCD") or not rep.isdigit():
            raise SystemExit("invalid experiment")
        data = dict(payload(q, arm), model=s.chat_model)
        body = compact(data).encode()
        meta = dict(
            phase=args.send,
            experiment=case,
            question=q,
            arm=arm,
            model=s.chat_model,
            purpose="fixed-public-evidence completion",
            round=1,
            retry=False,
            payload_sha256=hashlib.sha256(body).hexdigest(),
        )
        with httpx.Client(timeout=30, follow_redirects=False) as client:
            stream(
                client,
                s.chat_base_url + "/chat/completions",
                s.deepseek_api_key.get_secret_value(),
                body,
                meta,
            )


if __name__ == "__main__":
    main()
