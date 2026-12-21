"""Independent offline gate checks; run pytest on this file explicitly.

Only an ephemeral test journal is used. The network transport is a synchronous
mock. No credentials or production services are used by this test.
"""

import httpx
import pytest

from eval import study_live as live


def test_budget_before_send_and_after_failure(tmp_path, monkeypatch):
    book = tmp_path / "mock.jsonl"
    monkeypatch.setattr(live, "BOOK", book)
    sends = []
    endpoint = "https://fixture.invalid/example"
    marker = "do-not-log-this-fixture"

    def mock(request):
        sends.append(request.url)
        assert str(request.url) == endpoint and request.method == "POST"
        # At transport entry the slot must already be visible to a separate reader.
        with live.journal(book) as (rows, _):
            assert len(rows) == len(sends)
            row = rows[-1]
            assert row["state"] == "pending" and row["left"] == 400 - len(sends)
        kind = row["experiment"]
        if kind == "timeout":
            raise httpx.ReadTimeout(marker)
        if kind == "redirect":
            return httpx.Response(307, headers={"location": "/elsewhere"})
        if kind == "rate-limit":
            return httpx.Response(429, text=marker)
        if kind == "cut":
            return httpx.Response(200, text='data: {"choices":[]}\n')
        if kind == "no-usage":
            return httpx.Response(200, text="data: [DONE]\n")
        if kind == "malformed":
            return httpx.Response(200, text="data: {\n")
        assert kind == "ok"
        chunk = {
            "choices": [{"finish_reason": "stop", "delta": {"content": "OK"}}],
            "usage": {
                "prompt_tokens": 4,
                "completion_tokens": 1,
                "prompt_cache_hit_tokens": 3,
            },
        }
        return httpx.Response(
            200, text=f"data: {live.compact(chunk)}\n\ndata: [DONE]\n"
        )

    with httpx.Client(transport=httpx.MockTransport(mock)) as client:

        def call(experiment):
            live.stream(
                client,
                endpoint,
                marker,
                b"{}",
                {"phase": "joint", "experiment": experiment},
            )

        with pytest.raises(FileNotFoundError):
            call("missing")
        book.touch()
        for case in [
            "timeout",
            "redirect",
            "rate-limit",
            "cut",
            "malformed",
            "no-usage",
        ]:
            with pytest.raises(SystemExit):
                call(case)
        call("ok")
        with pytest.raises(RuntimeError):
            call("timeout")
        assert len(sends) == 7
        assert marker not in book.read_text()
        with live.journal(book) as (rows, _):
            assert len(rows) == 7
            assert all(r["state"] not in {"pending", "ok"} for r in rows[:-1])
            assert rows[-1]["state"] == "ok" and rows[-1]["left"] == 393
            assert rows[-1]["usage"]["prompt_cache_hit_tokens"] == 3


def test_phase_limit_and_crash_reservation(tmp_path):
    path = tmp_path / "book"
    path.touch()
    assert sum(live.PLAN.values()) == live.LIMIT == 400
    for i in range(live.PLAN["reserve"]):
        live.reserve(path, {"phase": "reserve", "experiment": f"crash{i}"})
    with pytest.raises(RuntimeError):
        live.reserve(path, {"phase": "reserve", "experiment": "over"})
    with pytest.raises(RuntimeError):
        live.reserve(path, {"phase": "joint", "experiment": "crash0"})
    live.finish(path, 1, state="timeout")
    with pytest.raises(ValueError):
        live.finish(path, 1, state="ok")
    with live.journal(path) as (rows, _):
        assert len(rows) == live.PLAN["reserve"]
        assert all(r["state"] == "pending" for r in rows[1:])


def test_global_cap_and_torn_suffix():
    # Author's multiprocess self-test, rerun alongside the independent checks.
    live.check()
