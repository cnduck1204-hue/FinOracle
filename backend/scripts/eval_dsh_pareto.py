"""Isolated paired DSH evaluation. From backend, with the local Compose images:

.venv/Scripts/python scripts/eval_dsh_pareto.py --out <scratch>  # networkless smoke
.venv/Scripts/python scripts/eval_dsh_pareto.py --out <one-ledger-directory> \
    --cases <id-question-stratum.jsonl> --mysql-host <clone> --redis-host <clone> --live [--limit 3]

Use the SAME output directory for every live batch. A launch never repeats a
started (case, arm). Only --live enables supplier access and real API sessions.
The API writes normal chat history to a disposable clone on finoracle_default.
No migrations, bootstrap or published ports. EVAL_MYSQL_{USER,PASSWORD,DATABASE}
can override credentials and schema for the clone.
"""

import argparse
import asyncio
import hashlib
import json
import os
import secrets
import subprocess
import time
import uuid
from pathlib import Path

import httpx

BACKEND = Path(__file__).resolve().parents[1]
LOCAL = "http://127.0.0.1:8917"
BRIDGE = "http://127.0.0.1:8091"
J1 = "优先采用测算工具的原值判定"
J1_NEW = J1 + "；按题设和适用依据确定数值关系，首判与后文均须与测算方向一致"
BASE_CALLS, BASE_TOKENS = 24, 119265


def launch(args):
    from dotenv import dotenv_values

    out = args.out.resolve()
    out.mkdir(exist_ok=True, parents=True)
    log = out / ("ledger.jsonl" if args.live else "smoke.jsonl")
    if args.live and not args.cases:
        raise ValueError("--live requires --cases")
    if not args.live and log.exists():
        raise ValueError("use a new smoke output directory")
    config = dotenv_values(BACKEND / ".env") if args.live else {}
    token = secrets.token_hex(32)
    # Run the shipped bridge, not a source-patched copy. Never alter recorded snapshots.
    for name in ("bridge.mjs", "profile.yml"):
        src = (BACKEND / "dsh" / name).read_text(encoding="utf8")
        snapshot = out / name
        if not snapshot.exists():
            snapshot.write_text(src, encoding="utf8")
        elif snapshot.read_text(encoding="utf8") != src:
            raise RuntimeError(f"DSH changed since the first batch: {name}")
    model = config.get("CHAT_MODEL", "deepseek-v4-flash")
    if model not in {"deepseek-v4-flash", "deepseek-flash"}:
        raise ValueError("expected production Flash")
    dsh_env = dict(
        FINORACLE_DSH_TOKEN=token,
        FINORACLE_DSH_HOST="127.0.0.1",
        CHAT_MODEL=model,
        CHAT_BASE_URL=LOCAL,
        DEEPSEEK_API_KEY=token,
    )
    api_env = dict(
        CHAT_DSH_TOKEN=token,
        CHAT_DSH_URL=BRIDGE,
        CHAT_MODEL=model,
        EMBEDDING_BASE_URL=LOCAL,
        GRAPH_LLM_ENABLED="false",
        LOG_LEVEL="WARNING",
        MYSQL_HOST=args.mysql_host or "offline",
        JWT_SECRET_KEY=secrets.token_hex(32),
        MYSQL_PORT="3306",
        REDIS_HOST=args.redis_host or "offline",
        REDIS_PORT="6379",
        MILVUS_URI="http://milvus:19530",
        PYTHONPATH="/app",
        PYTHONDONTWRITEBYTECODE="1",
    )
    if args.live:
        for key in (
            "ADMIN_USERNAME ADMIN_EMAIL ADMIN_PASSWORD DASHSCOPE_API_KEY DEEPSEEK_API_KEY "
            "EMBEDDING_MODEL EMBEDDING_DIMENSION CHAT_TIMEOUT_SECONDS REDIS_DB"
        ).split():
            api_env[key] = config[key]
        for key in ("MYSQL_USER", "MYSQL_PASSWORD", "MYSQL_DATABASE"):
            api_env[key] = os.environ.get("EVAL_" + key, config[key])
        if (
            config["CHAT_BASE_URL"].rstrip("/") != "https://api.deepseek.com"
            or config["EMBEDDING_BASE_URL"].rstrip("/")
            != "https://dashscope.aliyuncs.com/compatible-mode/v1"
        ):
            raise ValueError("unexpected provider URL")
    else:
        api_env.update(
            MYSQL_USER="smoke",
            MYSQL_PASSWORD=token,
            MYSQL_DATABASE="smoke",
        )

    def docker(env, *opts, detach=False):
        cmd = ["docker", "run", "--rm", "--pull=never", "--no-healthcheck"]
        for name in env:
            cmd.extend(["-e", name])
        result = subprocess.run(
            [*cmd, *opts],
            env=os.environ | env,
            check=True,
            stdout=subprocess.PIPE if detach else None,
            text=True,
        )
        return result.stdout.strip() if detach else None

    cid = docker(
        dsh_env,
        "-d",
        "--network",
        "finoracle_default" if args.live else "none",
        "--read-only",
        "--tmpfs",
        "/tmp",
        "--tmpfs",
        "/var/lib/finoracle-dsh:uid=1000,gid=1000,exec",
        "-v",
        f"{out / 'bridge.mjs'}:/app/bridge.mjs:ro",
        "-v",
        f"{out / 'profile.yml'}:/app/profile.yml:ro",
        "finoracle-dsh:local",
        detach=True,
    )
    try:
        cases = ["-v", f"{args.cases.resolve()}:/cases.jsonl:ro"] if args.live else []
        docker(
            api_env,
            "--network",
            f"container:{cid}",
            "--init",
            *cases,
            "-v",
            f"{BACKEND / 'app'}:/app/app:ro",
            "-v",
            f"{BACKEND / 'scripts'}:/app/scripts:ro",
            "-v",
            f"{out}:/out",
            "finoracle-api:local",
            "python",
            "-u",
            "/app/scripts/eval_dsh_pareto.py",
            "--inside",
            "--out",
            "/out",
            "--limit",
            str(args.limit),
            "--arms",
            *args.arms,
            "--token-cap",
            str(args.token_cap),
            *(["--live", "--cases", "/cases.jsonl"] if args.live else []),
        )
    finally:
        subprocess.run(
            ["docker", "stop", "--time", "2", cid], stdout=subprocess.DEVNULL
        )


class Meter:
    """Single-flight, write-ahead accounting. Unknown usage stops further traffic."""

    def __init__(self, args):
        import fcntl

        self.args = args
        path = args.out / ("ledger.jsonl" if args.live else "smoke.jsonl")
        self.log = path.open("a+", encoding="utf8")
        fcntl.flock(self.log, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.log.seek(0)
        records = [json.loads(line) for line in self.log]
        self.started = {(r["id"], r["arm"]) for r in records if r["event"] == "start"}
        self.calls, self.tokens = BASE_CALLS, BASE_TOKENS
        self.pending = False
        self.reader = None
        self.stop = None
        self.case = {}
        self.t0 = time.perf_counter()
        for row in records:
            if row["event"] == "send":
                if self.pending or row["n"] != self.calls + 1:
                    raise RuntimeError("ledger discontinuity")
                self.pending = True
                self.calls += 1
            elif row["event"] == "receive":
                if not self.pending or row["n"] != self.calls or not row["usage"]:
                    raise RuntimeError("unresolved supplier usage")
                self.pending = False
                self.tokens += row["usage"]["total_tokens"]
        if self.pending:
            raise RuntimeError("unresolved supplier request")

    def ms(self):
        return round((time.perf_counter() - self.t0) * 1000, 3)

    def emit(self, event, **fields):
        item = dict(event=event, at=time.time(), ms=self.ms(), **self.case, **fields)
        self.log.write(
            json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n"
        )
        self.log.flush()
        if event in {"send", "receive", "start", "end"}:
            os.fsync(self.log.fileno())

    def reserve(self, body, raw, chat):
        if not self.case or self.stop or self.pending:
            return False
        thinking = self.case["arm"] == "C1"
        if chat and (
            body.get("model") != os.environ["CHAT_MODEL"]
            or body.get("max_tokens") != 2048
            or body.get("stream") is not True
            or not body.get("stream_options", {}).get("include_usage")
            or body.get("thinking") != {"type": "enabled" if thinking else "disabled"}
            or body.get("reasoning_effort") != ("low" if thinking else None)
        ):
            self.stop = "unexpected DSH wire options"
        if not chat and (
            body.get("model") != "text-embedding-v4" or len(body["input"]) != 1
        ):
            self.stop = "unexpected embedding request"
        # Pad the entire UTF-8 wire size for templates, plus the output ceiling.
        reserve = len(raw) + (4096 + 2048 if chat else 256)
        if self.calls >= 400 or self.tokens + reserve > self.args.token_cap:
            self.stop = "cumulative budget"
        if self.stop or self.count >= 8:
            self.emit("blocked", reason=self.stop or "eight requests", reserve=reserve)
            return False
        self.count += 1
        self.calls += 1
        self.pending = True
        self.reserved = reserve
        # Keep the question, tools and evidence, never log headers or hidden reasoning.
        for msg in body.get("messages", []):
            if "reasoning_content" in msg:
                msg["reasoning_chars"] = len(msg.pop("reasoning_content") or "")
        self.emit(
            "send",
            n=self.calls,
            provider="deepseek" if chat else "dashscope",
            reserve=reserve,
            request=body,
            sha256=hashlib.sha256(raw).hexdigest(),
        )
        return True

    def settle(self, info):
        usage = info.get("usage")
        total = (usage or {}).get("total_tokens")
        if type(total) is not int or total <= 0 or total > self.reserved:
            self.stop = "usage missing or out of bounds"
        if type(total) is int and total > 0:
            self.tokens += total
        self.emit("receive", n=self.calls, cumulative_tokens=self.tokens, **info)
        self.pending = False


def fixture(req):
    body = json.loads(req.content)
    if req.url.path.endswith("embeddings"):
        return httpx.Response(
            200, json={"usage": {"prompt_tokens": 2, "total_tokens": 2}}
        )
    tool = body["messages"][-1]["role"] == "user"
    delta = {"role": "assistant"}
    if body["thinking"]["type"] == "enabled":
        delta["reasoning_content"] = "synthetic"
        if not tool and not any(
            m.get("reasoning_content") == "synthetic" for m in body["messages"]
        ):
            raise ValueError("missing reasoning replay")
    if tool:
        delta["tool_calls"] = [
            {
                "index": 0,
                "id": "call_1",
                "type": "function",
                "function": {"name": "lookup", "arguments": "{}"},
            }
        ]
    else:
        delta["content"] = "complete"

    def chunk(delta, reason=None):
        data = dict(
            id="test",
            object="chat.completion.chunk",
            created=1,
            model=body["model"],
            choices=[dict(index=0, delta=delta, finish_reason=reason)],
        )
        if reason:
            data["usage"] = dict(
                prompt_tokens=44,
                prompt_cache_hit_tokens=4,
                completion_tokens=5,
                total_tokens=49,
            )
        return "data: " + json.dumps(data) + "\n\n"

    return httpx.Response(
        200,
        text=chunk(delta)
        + chunk({}, "tool_calls" if tool else "stop")
        + "data: [DONE]\n\n",
    )


def install_meter(app, meter, client):
    from fastapi import Request, Response
    from fastapi.responses import StreamingResponse

    @app.post("/chat/completions")
    @app.post("/embeddings")
    async def dispatch(request: Request):
        chat = request.url.path == "/chat/completions"
        raw = await request.body()
        body = json.loads(raw)
        if not meter.reserve(body, raw, chat):
            return Response(status_code=403)
        target = (
            "https://api.deepseek.com"
            if chat
            else "https://dashscope.aliyuncs.com/compatible-mode/v1"
        )
        key = os.environ.get(
            "DEEPSEEK_API_KEY" if chat else "DASHSCOPE_API_KEY", "local"
        )
        info = dict(usage=None, status=None)
        req = client.build_request(
            "POST",
            target + request.url.path,
            content=raw,
            headers={
                "Authorization": "Bearer " + key,
                "Content-Type": "application/json",
            },
        )
        try:
            response = await client.send(req, stream=chat)
            info["status"] = response.status_code
            if not response.is_success or not chat:
                data = await response.aread()
                if response.is_success:
                    info["usage"] = response.json().get("usage")
                    info["response_id"] = response.json().get("id")
                meter.settle(info)
                return Response(
                    data,
                    status_code=response.status_code,
                    media_type="application/json",
                )
        except Exception as exc:
            meter.settle(info | {"error": type(exc).__name__})
            return Response(status_code=502)

        # Drain a sent request even if the 30 s API deadline closes DSH first.
        # Record the user stream's EOF before waiting for any trailing usage.
        queue = asyncio.Queue()

        async def read_supplier():
            try:
                async for line in response.aiter_lines():
                    if line.startswith("data:") and line[5:].strip() != "[DONE]":
                        part = json.loads(line[5:])
                        info.setdefault("model", part.get("model"))
                        info.setdefault("response_id", part.get("id"))
                        for choice in part.get("choices", []):
                            if choice.get("finish_reason"):
                                info["finish_reason"] = choice["finish_reason"]
                        if part.get("usage"):
                            info["usage"] = part["usage"]
                    queue.put_nowait(line + "\n")
            except Exception as exc:
                info["error"] = type(exc).__name__
            finally:
                meter.settle(info)
                queue.put_nowait(None)
                await response.aclose()

        async def generate():
            while (line := await queue.get()) is not None:
                yield line

        meter.reader = asyncio.create_task(read_supplier())
        return StreamingResponse(generate(), media_type="text/event-stream")


async def smoke(c, meter):
    headers = {"Authorization": "Bearer " + os.environ["CHAT_DSH_TOKEN"]}
    for arm in ("A", "B", "C1"):
        meter.case = dict(id="mock", arm=arm)
        meter.count = 0
        tool = dict(
            name="lookup",
            description="Look up an article",
            parameters={"type": "object", "properties": {}},
        )
        turn = str(uuid.uuid4())
        payload = dict(
            turn_id=turn,
            session_id=str(uuid.uuid4()),
            question="test",
            contract=dict(
                system_prompt=J1_NEW if arm == "B" else J1,
                max_model_calls=8,
                think=arm == "C1",
                tools=[dict(type="function", function=tool)],
            ),
        )
        async with c.stream(
            "POST", BRIDGE + "/turns", headers=headers, json=payload
        ) as res:
            res.raise_for_status()
            async for line in res.aiter_lines():
                frame = json.loads(line)
                if frame["type"] == "tool":
                    r = await c.post(
                        LOCAL + "/embeddings",
                        json=dict(model="text-embedding-v4", input=["test"]),
                    )
                    r.raise_for_status()
                    r = await c.post(
                        f"{BRIDGE}/turns/{turn}/tools/{frame['id']}",
                        json={"ok": True},
                        headers=headers,
                    )
                    r.raise_for_status()
                if frame["type"] == "end":
                    assert frame.get("usage", {}).get("totalTokens") == 49, (
                        frame,
                        meter.stop,
                    )
        assert frame == {"type": "done", "text": "complete"} and meter.count == 3
        print(arm, "offline tool roundtrip passed")
    assert meter.tokens == BASE_TOKENS + 300 and meter.calls == BASE_CALLS + 9
    meter.count = 8
    assert not meter.reserve(
        {"model": "text-embedding-v4", "input": ["test"]}, b"test", False
    )
    meter.count = 0
    meter.tokens = meter.args.token_cap - 1
    assert not meter.reserve(
        {"model": "text-embedding-v4", "input": ["test"]}, b"test", False
    )
    assert meter.stop == "cumulative budget"


async def evaluate(c, meter):
    from eval_finoracle_bench import load_bench, parse_sse_stream_lines

    from app.agent import dsh
    from app.core.config import get_settings

    settings = get_settings()
    args = meter.args
    items = load_bench(args.cases)
    if (
        len({item["id"] for item in items}) != len(items)
        or dsh.SYSTEM_PROMPT.count(J1) != 1
    ):
        raise ValueError("duplicate id or unexpected prompt")
    login = await c.post(
        "auth/login",
        json=dict(
            identifier=settings.admin_username,
            password=settings.admin_password.get_secret_value(),
        ),
    )
    login.raise_for_status()
    c.headers["Authorization"] = "Bearer " + login.json()["access_token"]
    baseline, original = dsh.SYSTEM_PROMPT, dsh._frames
    dsh._ADMISSION_ATTEMPTS = 1
    dsh.needs_deliberation = lambda _question: meter.case["arm"] == "C1"

    async def frames(client, url, headers, payload):
        if payload["contract"]["think"] != (meter.case["arm"] == "C1"):
            raise RuntimeError("unexpected reasoning route")
        tools = 0
        async for frame in original(client, url, headers, payload):
            if frame["type"] == "tool":
                tools += 1
                if tools > 6:
                    meter.emit("blocked", reason="six tools")
                    raise ValueError("six tools")
            if frame["type"] == "end":
                meter.emit("dsh", frame=frame)
            yield frame

    dsh._frames = frames
    completed = 0
    for i, item in enumerate(items):
        shift = i % len(args.arms)
        for arm in args.arms[shift:] + args.arms[:shift]:
            if (item["id"], arm) in meter.started:
                continue
            if (
                completed >= args.limit
                or meter.calls >= 400
                or meter.tokens >= args.token_cap
            ):
                return
            session = await c.post("chat/sessions")
            session.raise_for_status()
            rid = str(uuid.uuid4())
            body = dict(
                session_id=session.json()["id"],
                question=item["question"],
                request_id=rid,
            )
            dsh.SYSTEM_PROMPT = baseline.replace(J1, J1_NEW) if arm == "B" else baseline
            meter.case = dict(
                id=item["id"], arm=arm, stratum=item.get("stratum"), rid=rid
            )
            meter.count = 0
            meter.t0 = time.perf_counter()
            meter.emit("start", request=body)
            stream = []
            meter.t0 = time.perf_counter()
            error = None
            try:
                async with c.stream(
                    "POST", "chat/stream", headers={"X-Request-ID": rid}, json=body
                ) as res:
                    res.raise_for_status()
                    async for line in res.aiter_lines():
                        stream.append((meter.ms(), line))
            except httpx.HTTPError as exc:
                error = type(exc).__name__
            total = meter.ms()
            if meter.reader is not None:
                await meter.reader
            parsed = parse_sse_stream_lines(stream)
            result = dict(
                ttft_ms=parsed["ttft_ms"],
                total_ms=total,
                tools=parsed["tool_calls"],
                failed=parsed["protocol_failed"],
                calls=meter.count,
                cumulative_calls=meter.calls,
                cumulative_tokens=meter.tokens,
                error=error,
            )
            meter.emit(
                "end",
                stream=stream,
                answer=parsed["done_payload"].get("answer"),
                **result,
            )
            print(item["id"], arm, json.dumps(result), flush=True)
            completed += 1
            meter.case = {}
            if meter.stop or meter.pending or error or not meter.count:
                raise RuntimeError(
                    meter.stop or "incomplete turn, review ledger before continuation"
                )


async def inside(args):
    import uvicorn

    from app.main import app

    ready = asyncio.Event()

    class Server(uvicorn.Server):
        async def startup(self, sockets=None):
            await super().startup(sockets)
            ready.set()

    meter = Meter(args)
    transport = None if args.live else httpx.MockTransport(fixture)
    async with (
        httpx.AsyncClient(transport=transport, timeout=45, trust_env=False) as supplier,
        httpx.AsyncClient(
            base_url=LOCAL + "/api/v1/", timeout=90, trust_env=False
        ) as c,
    ):
        install_meter(app, meter, supplier)
        server = Server(
            uvicorn.Config(
                app,
                host="127.0.0.1",
                port=8917,
                log_level="warning",
                access_log=False,
                lifespan="off",
            )
        )
        task = asyncio.create_task(server.serve())
        try:
            await asyncio.wait_for(ready.wait(), 15)
            health = await c.get(
                BRIDGE + "/health",
                headers={"Authorization": "Bearer " + os.environ["CHAT_DSH_TOKEN"]},
            )
            health.raise_for_status()
            if args.live:
                await evaluate(c, meter)
            else:
                await smoke(c, meter)
        finally:
            server.should_exit = True
            await task
            if args.live:
                from app.cache.redis import redis_client
                from app.db.session import engine
                from app.rag.indexing import close_query_embedding

                await close_query_embedding()
                await redis_client.aclose()
                await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--live", action="store_true")
    parser.add_argument(
        "--mysql-host", help="temporary MySQL container on finoracle_default"
    )
    parser.add_argument(
        "--redis-host", help="temporary Redis container on finoracle_default"
    )
    parser.add_argument("--inside", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument(
        "--limit", type=int, default=90, help="maximum new case-arm pairs"
    )
    parser.add_argument(
        "--arms", nargs="+", choices=["A", "B", "C1"], default=["A", "B", "C1"]
    )
    parser.add_argument(
        "--token-cap",
        type=int,
        default=480000,
        help="cumulative, increase only with explicit authorization",
    )
    args = parser.parse_args()
    if len(set(args.arms)) != len(args.arms) or args.limit <= 0:
        parser.error("require distinct arms and a positive limit")
    if args.live:
        hosts = (
            (os.getenv("MYSQL_HOST"), os.getenv("REDIS_HOST"))
            if args.inside
            else (args.mysql_host, args.redis_host)
        )
        if any(
            not h
            or h.lower().split(".")[0]
            in {
                "mysql",
                "redis",
                "finoracle-mysql-1",
                "finoracle-redis-1",
                "localhost",
                "127",
            }
            for h in hosts
        ):
            parser.error("supply disposable --mysql-host and --redis-host containers")
    if args.inside:
        asyncio.run(inside(args))
    else:
        launch(args)
