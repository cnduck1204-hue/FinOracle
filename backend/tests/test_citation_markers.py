"""Offline regression: a complete ID may have lost one bracket on either side."""

import asyncio
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.agent.delivery import TurnEvidence, _candidate_blocks, split_stream_text
from app.main import app
from app.services.chat_sessions import _restore_result
from tests.test_chat_api import (
    SESSIONS,
    URL,
    event_payload,
    event_payloads,
    find_evidence,
    post_stream,
    tool_frame,
)
from tests.test_chat_api import (
    mock_bridge as mock_bridge,
)
from tests.test_chat_api import (
    search as search,
)
from tests.test_chat_api import (
    session_owner as session_owner,
)

A, B, C = (f"e{n:016x}" for n in (16, 17, 26))
DAMAGED = f"[[{A}]][{B}]][{C}]]"
LEGAL = (
    "银监发[2024]3号、文号［2024］2号、第十七条、第二十六条；"
    "数组 x[1] 与 y[2]，区间[2, 5]，[[1,2],[3,4]]；[2025]年度。"
    "[1](https://example.com) [附录](#a) `a[5]` $x[2] = a[1]$ \\([1]+[2]\\)"
)


def render(text):
    evidence = TurnEvidence(sources={key: {} for key in (A, B, C)})
    blocks, missing = _candidate_blocks(text, evidence)
    assert not missing and len(blocks) == 1
    block = blocks[0]
    numbers = {key: n for n, key in enumerate(block.evidence_ids, 1)}
    return block.render(numbers, {}), block


def test_numbering_follows_first_bound_occurrence_and_reuses_the_exact_id():
    text, block = render(f"对照{DAMAGED}。补充[[{B}]]；{LEGAL}")
    assert block.evidence_ids == (A, B, C)
    assert text == f"对照[1][2][3]。补充[2]；{LEGAL}"
    assert render(f"对照[{A}，{B}]。")[0] == "对照[1][2]。"
    assert render(f"自写[1]不等于核验[[{B}]]。")[0] == r"自写\[1]不等于核验[1]。"


@pytest.mark.parametrize(
    "marker",
    [DAMAGED, f"[{A}]", f"[[{A}]", f"［{A}］］", f"[{A}", A, f"[{A}，{B}]"],
)
def test_no_alias_or_bracket_fragment_in_any_two_frames_or_one_character_frames(marker):
    raw = f"前文{marker}。后文{LEGAL}。"
    expected = f"前文。后文{LEGAL}。"
    for i in range(len(raw) + 1):
        left, tail = split_stream_text(raw[:i])
        right, pending = split_stream_text(tail + raw[i:])
        assert not pending and left + right == expected, i
    pending = preview = ""
    for char in raw:
        visible, pending = split_stream_text(pending + char)
        preview += visible
        assert expected.startswith(preview)
    assert not pending and preview == expected


def test_wrong_partial_and_out_of_turn_keys_are_not_guessed_or_silently_validated():
    forged = f"[{A}]]"
    assert _candidate_blocks("伪造" + forged, TurnEvidence()) == ([], True)
    assert _candidate_blocks("旧编号[[1]]", TurnEvidence()) == ([], True)
    for literal in (
        "`a = [[1]]`",
        "```text\nx = [[1]]\n```",
        "$A=[[1]]$",
        "[e1234](#a)",
    ):
        assert render(literal)[0] == literal
    text, block = render(f"可以[[{B}]][e1234后文[[e000000000000ffff]]。")
    assert text == "可以[1]后文。"
    assert block.cleaned_markers and block.evidence_ids == (B,)
    assert render(f"`示例[{A}]]` 可查[[{B}]]。")[0] == "`示例` 可查[1]。"
    assert render(f"```text\n[{A}]]\nx[1]\n```")[0] == "```text\n\nx[1]\n```"
    widget = '```ui:checklist\n{"items":[{"text":"对照' + DAMAGED + '"}]}\n```'
    assert render(widget)[0] == widget.replace(DAMAGED, "[1][2][3]")


@pytest.mark.parametrize("modern", [False, True])
def test_asymmetric_alias_across_old_and_new_dsh_frames_to_sse_and_history(
    search, mock_bridge, modern
):
    aliases = []

    async def frames(_client, _payload, results):
        yield tool_frame()
        yield {"type": "start", **({"attempt": 2} if modern else {})}
        alias = find_evidence(results, "第六条")["id"]
        aliases.append(alias)
        raw = f"专项检查。[{alias}]]\n\n参见[[{alias}]]。{LEGAL}"
        for part in [raw[:10], raw[10:23], raw[23:24], raw[24:]]:
            yield {"type": "text", "text": part}
        if modern:
            yield {"type": "end", "attempt": 2, "state": "completed"}
        yield {"type": "done", "text": raw}

    mock_bridge(frames)
    wire = search.client.post(URL, json={"question": "专项检查如何处理？"}).text
    assert aliases[0] not in wire
    assert "".join(x["text"] for x in event_payloads(wire, "answer_delta")) == (
        f"专项检查。\n\n参见。{LEGAL}"
    )
    done = event_payload(wire, "done")
    assert done["answer"] == f"专项检查。[1]\n\n参见[1]。{LEGAL}"
    assert done["answer"] == "\n\n".join(
        x["text"] for x in event_payloads(wire, "paragraph")
    )
    (source,) = done["citations"]
    assert source["number"] == 1 and source["article"] == "第六条"
    session = event_payload(wire, "turn")["session_id"]
    (turn,) = search.client.get(f"{SESSIONS}/{session}").json()["turns"]
    assert turn["result"]["answer"] == done["answer"]
    assert turn["result"]["citations"] == done["citations"]

    # Old ledger: B has a delivered number, C was merely seen by tools. A dangling
    # pointer to an undelivered number must never redirect to a different chunk.
    payload = {
        "trace": {"citation_numbers": {A: 99, B: 1, C: None}},
        "result": {**turn["result"], "answer": f"历史{DAMAGED}。{LEGAL}"},
    }
    extra = "\n\n[e1234](#a) `[e1234]` $x[e1234]$\n\n```python\nx = [[example]]\n```"
    payload["result"]["answer"] += extra
    before = deepcopy(payload)
    result = _restore_result(SimpleNamespace(payload=payload))
    assert (
        result.answer
        == f"历史（历史引用未能还原）[1]（历史引用未能还原）。{LEGAL}{extra}"
    )
    assert payload == before
    assert not _restore_result(SimpleNamespace(payload={"result": None}))
    del payload["trace"]
    assert (
        _restore_result(SimpleNamespace(payload=payload)).answer.count("未能还原") == 3
    )


def test_disconnect_mid_alias_never_persists_preview_or_a_fabricated_reference(
    search, mock_bridge
):
    session = search.client.post(SESSIONS).json()["id"]
    disconnected = asyncio.Event()
    wire = []

    async def frames(_client, _payload, results):
        yield tool_frame()
        alias = find_evidence(results, "第六条")["id"]
        yield {"type": "text", "text": "前文[" + alias[:10]}
        await asyncio.Future()

    async def send(message):
        body = message.get("body", b"")
        wire.append(body)
        if b"event: answer_delta" in body:
            disconnected.set()

    async def run():
        body = {
            "question": "专项检查如何处理？",
            "session_id": session,
            "request_id": str(uuid4()),
        }
        await asyncio.wait_for(
            post_stream(app, send, body=body, disconnected=disconnected), 5
        )

    mock_bridge(frames)
    asyncio.run(run())
    assert event_payload(b"".join(wire).decode(), "answer_delta") == {"text": "前文"}
    (turn,) = search.client.get(f"{SESSIONS}/{session}").json()["turns"]
    assert turn["state"] == "interrupted" and turn["result"] is None
