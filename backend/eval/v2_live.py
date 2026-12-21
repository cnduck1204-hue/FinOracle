"""One pre-registered four-request AB/BA experiment. Offline unless --send.

Only the two public fixtures below, never a user conversation. The historical
journal must be intact and still at 47 for the single online run. A stopped
run is not resumed, even after a failure or a provider tool request.
"""

import argparse
import json
import subprocess
from hashlib import sha256

import httpx

from app.agent.context import SYSTEM_PROMPT
from app.agent.regulatory_evidence import verified_basis
from app.agent.tools import CALC_TOOL, TOOL_DEFINITIONS
from eval import study_live as gate
from eval.study_panel import DAY, ROOT
from eval.v2_live_replay import fixture
from eval.v2_replay_cases import CASES
from eval.v2_tools import baseline_contract

PREFIX = "2281e969e0c05165a963ec5c418d62805ba7b0ecf07b24918500970127c82b30"
ORDER = [("TRIAL", "old"), ("TRIAL", "new"), ("CALENDAR", "new"), ("CALENDAR", "old")]
MODEL = "deepseek-flash"


def payload(key, arm, receipt):
    if arm == "old":
        contract = baseline_contract()
        prompt, tools = contract["prompt"], contract["tools"]
    else:
        prompt, tools = SYSTEM_PROMPT, TOOL_DEFINITIONS
        projection = """import { modelToolResult } from './dsh/bridge.mjs';
          import { readFileSync } from 'node:fs';
          console.log(JSON.stringify(modelToolResult(...JSON.parse(readFileSync(0, 'utf8')))))"""
        receipt = json.loads(
            subprocess.check_output(
                ["node", "--input-type=module", "-e", projection],
                cwd=ROOT / "backend",
                input=gate.compact([CALC_TOOL, receipt]).encode(),
            )
        )
    question = CASES[key]
    call = dict(
        id="call_0",
        type="function",
        function=dict(name=CALC_TOOL, arguments=gate.compact(question.calculate)),
    )
    return dict(
        model=MODEL,
        messages=[
            dict(
                role="system",
                content=prompt
                + f"\n当前业务日期（Asia/Shanghai）：{DAY}。本轮最多查询 6 次。",
            ),
            dict(role="user", content=question.question),
            dict(role="assistant", content="", tool_calls=[call]),
            dict(role="tool", tool_call_id="call_0", content=gate.compact(receipt)),
        ],
        tools=tools,
        temperature=0.2,
        max_tokens=768,
        thinking={"type": "disabled"},
        stream=True,
        stream_options={"include_usage": True},
    )


def plan():
    fixtures = {}
    for key in ("TRIAL", "CALENDAR"):
        receipt, refs, _, evidence = fixture(key)
        if not verified_basis(
            refs[0].document.title,
            tuple(r.article for r in refs),
            evidence.sources,
            DAY,
        ):
            raise ValueError("source edition or coverage mismatch")
        fixtures[key] = receipt
    for key, arm in ORDER:
        body = gate.compact(payload(key, arm, fixtures[key])).encode()
        meta = dict(
            phase="reserve",
            experiment=f"v2:{key}:{arm}",
            question=key,
            arm=arm,
            model=MODEL,
            purpose="fixed public calculation receipt, one generation",
            round=1,
            retry=False,
            payload_sha256=sha256(body).hexdigest(),
        )
        yield meta, body


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--send", action="store_true")
    send = parser.parse_args().send
    raw = gate.BOOK.read_bytes()
    if sha256(b"".join(raw.splitlines(keepends=True)[:94])).hexdigest() != PREFIX:
        raise SystemExit("original 47 reservations not intact")
    inputs = list(plan())
    if not send:
        for meta, body in inputs:
            print(meta["experiment"], len(body), meta["payload_sha256"])
        return
    if sha256(raw).hexdigest() != PREFIX:
        raise SystemExit("book no longer at pre-registered start; no retry")
    from app.core.config import GraphLlmSettings

    settings = GraphLlmSettings()
    if (
        settings.chat_base_url
        not in ("https://api.deepseek.com", "https://api.deepseek.com/v1")
        or settings.chat_model != MODEL
        or not settings.deepseek_api_key
    ):
        raise SystemExit("official endpoint, model and credentials required")
    for meta, body in inputs:
        with httpx.Client(timeout=30, follow_redirects=False) as client:
            gate.stream(
                client,
                settings.chat_base_url + "/chat/completions",
                settings.deepseek_api_key.get_secret_value(),
                body,
                meta,
            )


if __name__ == "__main__":
    main()
