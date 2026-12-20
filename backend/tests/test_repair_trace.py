from types import SimpleNamespace as NS
from uuid import uuid4

from app.schemas.search import SearchRequest
from app.services.chat_sessions import StartedTurn


def test_private_turn_trace():
    turn = StartedTurn(uuid4(), uuid4(), [])
    assert turn.trace == {}
    from app.agent.turn_trace import capture_searches, record_search, safe_text

    req = SearchRequest(query="threshold", top_k=3)
    response = NS(
        pipeline="hybrid", results=[NS(chunk_id=42, score=0.2, content="secret")]
    )
    with capture_searches(turn.trace):
        record_search(req, response, ["b", "a"], 12.34, cache_hit=False)
        other = {}
        with capture_searches(other):
            record_search(req, response, ["a", "b"], 10, cache_hit=True)
    record_search(req, response, [], 1, cache_hit=True)
    (a,) = turn.trace["searches"]
    (b,) = other["searches"]
    assert a["versions_sha256"] == b["versions_sha256"] and b["cache_hit"]
    assert a["hits"] == [{"rank": 1, "chunk_id": 42, "score": 0.2}]
    assert "secret" not in str(a)
    for text in [
        "Bearer abc123",
        "password: abc123",
        "token=abc123",
        "密码是abc123",
        'api_key="abc123"',
    ]:
        assert "abc123" not in safe_text(text)


def test_alias_mapping_distinguishes_version_and_chunk():
    from app.agent.turn_trace import citation_map, visible_sources

    version = uuid4()
    aliases = {"formerly": "v1", "unused": 91, "substance": 19}
    response = NS(
        citations=[
            NS(kind="version", version=NS(id=version), number=2),
            NS(kind="chunk", chunk_id=19, number=1),
        ]
    )
    assert citation_map(response, aliases, {"v1": NS(version_id=version)}) == {
        "formerly": 2,
        "substance": 1,
        "unused": None,
    }
    assert visible_sources(
        {
            "changes": [{"evidence_id": "substance"}],
            "version_evidence_id": "formerly",
            "content": "unused",
        },
        aliases,
    ) == {"formerly": "v1", "substance": 19}


def test_mixed_bad_alias_never_erases_valid_siblings():
    from app.agent.delivery import TurnEvidence, _candidate_blocks

    a, b = "e572bc8e58cb9441d", "ee987747066194f6d"
    ev = TurnEvidence(sources={a: {}, b: {}})
    raw = f"公式[[e2b6b358546e74a5e]]。条件[[{a}]]，要求[[{b}]]。"
    blocks, rejected = _candidate_blocks(raw, ev)
    assert not rejected and blocks[0].cleaned_markers
    assert blocks[0].render({a: 1, b: 2}, {}) == "公式。条件[1]，要求[2]。"
    blocks, rejected = _candidate_blocks(f"错[[ebad，且正确[[{a}]]", ev)
    assert blocks[0].render({a: 1}, {}) == "错，且正确[1]"
    assert _candidate_blocks("伪造[[e2b6b358546e74a5e]]", ev) == ([], True)
