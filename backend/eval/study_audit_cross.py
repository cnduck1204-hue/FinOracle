"""Re-count the closed journal without opening it for writing or sending requests.

Run from backend: .venv/bin/python -B -m eval.study_audit_cross
"""

import ast
import hashlib
import json
from collections import Counter
from pathlib import Path
from statistics import median

from eval.study_audit import BANK, FUND, RISK, TODAY, SearchResult, corpus
from eval.study_match_rules import Query, baseline, dimensions, features, rule
from eval.study_panel import payload, review

ROOT = Path(__file__).resolve().parents[2]
LIMITS = {
    "baseline": 60,
    "visual": 90,
    "latency": 100,
    "match": 60,
    "joint": 60,
    "reserve": 30,
}


def read_ledger():
    path = ROOT / "docs/finoracle-study/requests.jsonl"
    raw = path.read_bytes()
    assert raw.endswith(b"\n") and sum(LIMITS.values()) == 400
    reservations, results, experiments = {}, {}, set()
    for line in raw.splitlines():
        r = json.loads(line)
        n = r["n"]
        if r["event"] == "reserve":
            assert n == len(reservations) + 1 and 0 <= r["left"] == 400 - n
            assert r["state"] == "pending" and r["phase"] in LIMITS
            assert r["purpose"] and r["retry"] is (r["experiment"] == "series:0:R:1")
            assert r["experiment"] not in experiments
            experiments.add(r["experiment"])
            parts = r["experiment"].split(":")
            if len(parts) == 3:
                q, arm, rep = parts
                assert (q, arm) == (r["question"], r["arm"]) and rep.isdigit()
                assert r["round"] == 1
                body = dict(payload(q, arm), model=r["model"])
            else:
                batch, rep, arm, attempt = parts
                assert {"pilot": "latency", "series": "joint"}[batch] == r["phase"]
                assert rep.isdigit() and r["question"] == "MIN" and r["arm"] == arm
                assert attempt in {"R": {"1", "2"}, "F": {"1"}}[arm]
                assert int(attempt) == r["round"]
                body = dict(payload("MIN", "A"), model=r["model"])
                if arm == "R" and attempt == "1":
                    assert r["purpose"] == "plan"
                    body["messages"] = body["messages"][:2]
                    if batch == "series":
                        module = ast.parse(
                            Path(__file__).with_name("study_joint.py").read_text()
                        )
                        [fixed] = [
                            ast.literal_eval(s.value)
                            for s in module.body
                            if isinstance(s, ast.Assign)
                            and any(
                                getattr(t, "id", "") == "FIXED_PLAN" for t in s.targets
                            )
                        ]
                        body["messages"][0]["content"] += fixed
                else:
                    assert r["purpose"] == "after get_article"
            encoded = json.dumps(
                body, ensure_ascii=False, separators=(",", ":"), allow_nan=False
            ).encode()
            assert hashlib.sha256(encoded).hexdigest() == r["payload_sha256"], n
            reservations[n] = r
        else:
            assert r["event"] == "finish" and n in reservations and n not in results
            results[n] = r["result"]
    assert results.keys() == reservations.keys(), (
        "pending: charged, cannot certify a closed balance"
    )
    phases = Counter(r["phase"] for r in reservations.values())
    assert all(phases[p] <= v for p, v in LIMITS.items())
    tokens, rows = Counter(), []
    for n, meta in reservations.items():
        f = results[n]
        usage = f.get("usage") or {}
        if usage:
            assert (
                usage["total_tokens"]
                == usage["prompt_tokens"] + usage["completion_tokens"]
            )
            if {"prompt_cache_hit_tokens", "prompt_cache_miss_tokens"} <= usage.keys():
                assert (
                    usage["prompt_tokens"]
                    == usage["prompt_cache_hit_tokens"]
                    + usage["prompt_cache_miss_tokens"]
                )
            tokens.update(usage)
        events = f["events"]
        assert all(i < j and t <= u for (i, t), (j, u) in zip(events, events[1:]))
        if events:
            assert events[-1][0] == len(f["text"]) and events[-1][1] <= f["total_ms"]
        row = {
            "n": n,
            "case": meta["experiment"],
            "state": f["state"],
            "finish": f["finish_reason"],
            "delivery": None,
        }
        if meta["experiment"].count(":") != 2:
            # The joint arm has actual ASGI delivery records; do not replace them with standalone replay.
            row["delivery"] = "joint-see-asgi"
        elif f["state"] == "ok" and f["finish_reason"] == "stop" and f["text"].strip():
            a, _ = review(meta["question"], f["text"])
            row.update(
                delivery=a.status,
                review=a.evidence_review.state,
                checks=[c.state for c in a.checks or []],
                citations=[c.article for c in a.citations],
            )
            if meta["question"] == "H08":
                row.update(
                    third_draft="三分之一" in f["text"],
                    third_final="三分之一" in a.answer,
                )
            if meta["question"] == "LEV":
                row.update(excludes_equality="不含等于" in a.answer)
            if meta["question"] == "SOL":
                row.update(both_thresholds=all(v in a.answer for v in ("50%", "100%")))
        rows.append(row)
    return {
        "sha256": hashlib.sha256(raw).hexdigest(),
        "n": len(rows),
        "left": 400 - len(rows),
        "by_phase": phases,
        "retry": [r["experiment"] for r in reservations.values() if r["retry"]],
        "by_purpose": Counter(r["purpose"] for r in reservations.values()),
        "joint": audit_joint(reservations, results),
        "states": Counter(r["state"] for r in rows),
        "by_model": Counter(r["model"] for r in reservations.values()),
        "served": Counter(r.get("served_model") or "unknown" for r in results.values()),
        "usage_count": sum(bool(r.get("usage")) for r in results.values()),
        "tokens": tokens,
        "finish": Counter(r["finish"] or "missing" for r in rows),
        "delivery": Counter(r["delivery"] or "no-final-text" for r in rows),
        "rows": rows,
    }


def audit_joint(reservations, results):
    base = ROOT / "docs/finoracle-study"
    [pilot] = list(
        map(json.loads, (base / "joint-pilot.jsonl").read_text().splitlines())
    )
    assert pilot["failure"] == "outside frozen plan" and pilot["error"]
    ids = {r["experiment"]: n for n, r in reservations.items() if n > 28}
    assert results[ids.pop("pilot:0:R:1")]["finish_reason"] == "tool_calls"
    data = list(map(json.loads, (base / "joint-series.jsonl").read_text().splitlines()))
    assert len(data) == 18
    assert len({(d["rep"], d["arm"]) for d in data}) == 18
    orders = ["".join(d["arm"] for d in data if d["rep"] == i) for i in range(6)]
    assert len(set(orders)) == 6 and all(sorted(o) == list("FQR") for o in orders)
    for d in data:
        arm, rep = d["arm"], d["rep"]
        assert (
            d["state"] == "answered"
            and d["restored"]
            and d["citations"] == ["第二十六条"]
        )
        assert (
            len(d["tools"]) == 1 and len(d["models"]) == {"R": 2, "F": 1, "Q": 0}[arm]
        )
        assert d["sse"][-1][0] == "done" and not any(
            e == "answer_delta" for e, _ in d["sse"]
        )
        for attempt in range(1, len(d["models"]) + 1):
            result = results[ids.pop(f"series:{rep}:{arm}:{attempt}")]
            if arm == "R" and attempt == 1:
                assert result["finish_reason"] == "tool_calls"
            else:
                assert result["finish_reason"] == "stop"
                assert review("MIN", result["text"])[0].answer == d["answer"]
        if arm == "Q":
            assert d["metrics"] == [
                ["核心一级资本充足率", "≥5%"],
                ["一级资本充足率", "≥6%"],
                ["资本充足率", "≥8%"],
            ]
            assert d["checks"][0]["state"] == "verified" and d["checks"][0][
                "citations"
            ] == [1]
    assert not ids
    out = {}
    for arm in "RFQ":
        subset = [d for d in data if d["arm"] == arm]
        out[arm] = {
            "count": len(subset),
            "p50_total_ms": round(median(d["total_ms"] for d in subset), 3),
            "p50_paragraph_ms": round(
                median(
                    next(t for e, t in d["sse"] if e == "paragraph") for d in subset
                ),
                3,
            ),
            "needs_review": sum(d["review"]["state"] == "needs_review" for d in subset),
            "mentions_reserve": sum("储备" in d["answer"] for d in subset),
            "mentions_2.5%": sum("2.5%" in d["answer"] for d in subset),
        }
    return {"pilot_failure": pilot["failure"], "orders": orders, "series": out}


def match_probes():
    # Purposive, unblinded failure search. Never use these examples as a holdout.
    refs = corpus.__wrapped__()
    out = []
    for doc, label, topic, judgement in [
        (BANK, "第二十六条", "对资本充足率不足的罚款金额是多少？", "no-amount"),
        (
            BANK,
            "第二十六条",
            "对商业银行资本充足率年度报告的报送期限如何规定？",
            "no-deadline",
        ),
        (
            BANK,
            "第三十条",
            "系统重要性银行附加杠杆率具体是多少？",
            "no-additional-rate",
        ),
        (RISK, "第十三条", "本金逾期361天是否必须归为损失类？", "direct"),
        (FUND, "第八十七条", "参会份额不足一半，能否重开？", "direct"),
        (BANK, "第二十六条", "核心一级资本充足率最低要求是多少？", "direct"),
    ]:
        projected = SearchResult(
            **refs[doc, label].model_dump(),
            ordinal=1,
            score=0,
            keyword_rank=None,
            keyword_score=None,
            dense_rank=None,
            dense_score=None,
        )
        q = Query(f"《{doc}》{label}{topic}", TODAY)
        a, f = baseline(q, projected), features(q, projected)
        b = rule(f)
        out.append(
            {
                "question": q.text,
                "manual": judgement,
                "A": a,
                "B": b,
                "D": dimensions(a, b, f),
                "topic_matches": len(f["shared"]),
                "topic_total": f["grams"],
            }
        )
    return out


if __name__ == "__main__":
    print(
        json.dumps(
            {"ledger": read_ledger(), "match_probes": match_probes()},
            ensure_ascii=False,
            indent=2,
        )
    )
