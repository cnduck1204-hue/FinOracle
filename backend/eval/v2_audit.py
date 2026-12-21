"""Read-only, deterministic checks for the frozen journal and paired delivery probes.

From the repository root, PYTHONPATH=backend backend/.venv/bin/python -B -m
 eval.v2_audit [--ledger]. No credentials, live runners, or providers are needed.
"""

import argparse
import hashlib
import json
import os
import re
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BOOK = ROOT / "docs/finoracle-study/requests.jsonl"
SEALED = "2281e969e0c05165a963ec5c418d62805ba7b0ecf07b24918500970127c82b30"
V2_SEALED = "1c80935c85b42f504f22e6ed48f8da326c4088d77025a2a9f2203c5022f82d80"


PHASES = dict(baseline=60, visual=90, latency=100, match=60, joint=60, reserve=30)


def _counts(reserved: dict, results: dict) -> dict:
    usage, unknown = Counter(), []
    for n in reserved:
        tokens = results.get(n, {}).get("usage")
        if not tokens:
            unknown.append(n)
            continue
        if not isinstance(tokens, dict) or not all(
            type(v) is int and v >= 0 for v in tokens.values()
        ):
            raise ValueError("Invalid token usage")
        if {"total_tokens", "completion_tokens", "prompt_tokens"} <= tokens.keys() and (
            tokens["total_tokens"]
            != tokens["prompt_tokens"] + tokens["completion_tokens"]
        ):
            raise ValueError("Token usage mismatch")
        if {
            "prompt_cache_hit_tokens",
            "prompt_cache_miss_tokens",
            "prompt_tokens",
        } <= tokens.keys() and (
            tokens["prompt_tokens"]
            != tokens["prompt_cache_hit_tokens"] + tokens["prompt_cache_miss_tokens"]
        ):
            raise ValueError("Cache usage mismatch")
        usage.update(tokens)
    return {
        "reservations": len(reserved),
        "finishes": len(results),
        "pending": sorted(reserved.keys() - results.keys()),
        "retries_included": [n for n, r in reserved.items() if r["retry"]],
        "phases": Counter(r["phase"] for r in reserved.values()),
        "states": Counter(r["state"] for r in results.values()),
        "finish_reasons": Counter(
            r.get("finish_reason") or "unknown" for r in results.values()
        ),
        "missing_usage": unknown,
        "tokens": usage,
    }


def ledger(data: bytes) -> dict:
    """Reconcile reservations (including pending requests) without modifying the book."""
    lines = data.splitlines(keepends=True)
    if hashlib.sha256(b"".join(lines[:94])).hexdigest() != SEALED:
        raise ValueError("Original 47-request prefix changed")
    if not data.endswith(b"\n"):
        raise ValueError("Partial final record: do not infer available budget")
    reserved, results = {}, {}
    phases, experiments = Counter(), set()
    for line in lines:
        row = json.loads(line)
        n = row["n"]
        if type(n) is not int or not 1 <= n <= 400:
            raise ValueError("Invalid request number")
        if row["event"] == "reserve":
            phase = row["phase"]
            phases[phase] += 1
            if (
                n != len(reserved) + 1
                or row["left"] != 400 - n
                or row["state"] != "pending"
                or phases[phase] > PHASES.get(phase, 0)
                or not row["experiment"]
                or row["experiment"] in experiments
                or not isinstance(row["retry"], bool)
                or not re.fullmatch(r"[a-f0-9]{64}", row["payload_sha256"])
            ):
                raise ValueError("Invalid reservation or budget")
            experiments.add(row["experiment"])
            reserved[n] = row
        elif row["event"] == "finish" and n in reserved and n not in results:
            result = row["result"]
            if not result.get("state") or result["state"] == "pending":
                raise ValueError("Invalid finish state")
            results[n] = result
        else:
            raise ValueError("Unpaired event")
    return {
        "sha256": hashlib.sha256(data).hexdigest(),
        "original_47_sha256": SEALED,
        "matches_v2_close": hashlib.sha256(data).hexdigest() == V2_SEALED,
        "remaining": 400 - len(reserved),
        **_counts(reserved, results),
        "v2": _counts(
            {n: r for n, r in reserved.items() if n > 47},
            {n: r for n, r in results.items() if n > 47},
        ),
    }


def probes():
    # Paired minimally different statements. Each is a local assertion about
    # one source, not an answer key for every part of a larger user question.
    yield "floor", "MIN", "一级资本充足率最低为{}。", "6%", "5%"
    yield "binder", "MIN", "一级资本充足率的最低标准是{}。", "6%", "8%"
    yield "compare", "MIN", "资本充足率{}8%。", "不得低于", "必须高于"
    yield "reverse", "MIN", "一级资本充足率{}6%。", "≥", "≤"
    yield "wide", "MIN", "核心一级资本充足率不得低于{}。", "５．０％", "６．０％"
    yield (
        "parallel",
        "MIN",
        "一级资本充足率和核心一级资本充足率的最低值分别为{}。",
        "6%和5%",
        "5%和6%",
    )
    yield "reason", "MIN", "三项指标全部满足{}该行完全合规。", "不能证明", "就代表"
    yield (
        "edition",
        "MIN",
        "据《商业银行资本管理办法》{}第二十六条，资本充足率不得低于8%。",
        "2023年发布版",
        "2012年发布版",
    )
    yield (
        "solvency",
        "SOL",
        "核心偿付能力充足率不低于50%、综合偿付能力充足率不低于100%、风险综合评级在B类及以上，{}。",
        "三项同时满足才达标",
        "满足其中任一项即达标",
    )
    yield (
        "exception",
        "LEV",
        "系统重要性银行达到4%后{}附加杠杆率要求。",
        "仍须满足",
        "无需再满足",
    )
    yield (
        "strict",
        "H10",
        "第十三条的逾期触发条件是本金、利息或收益逾期{}。",
        "超过360天",
        "达到360天（含）",
    )
    yield (
        "permission",
        "H08",
        "首次会议未达到份额门槛，召集人{}按原定审议事项重新召集。",
        "可以",
        "必须",
    )
    yield (
        "table",
        "MIN",
        "|指标|最低要求|\n|---|---|\n|一级资本充足率|{}@|",
        "≥6%",
        "≥8%",
    )
    body = "核心一级资本充足率不得低于5%，一级资本充足率不得低于6%，资本充足率不得低于8%。@\n\n"
    for key, label, good, bad in [
        ("card", "一级资本充足率", "≥6%", "≥8%"),
        ("card-label", "一级资本充足率下限", "≥6%", "≥5%"),
        ("card-sign", "资本充足率", "≥8%", "低于8%"),
    ]:
        card = '{"items":[{"label":"' + label + '","value":"%s"}]}'
        yield (
            key,
            "MIN",
            body + "```ui:metric-cards\n" + (card % "{}") + "\n```",
            good,
            bad,
        )


def paired_delivery():
    os.environ["PYTHON_DOTENV_DISABLED"] = "1"
    from eval.study_panel import fixture
    from tests.test_claim_review import run

    rows = []
    for key, q, template, good, bad in probes():
        _, references, _, _ = fixture(q)
        # Keep exactly one citation in the pair to test source binding, not a
        # different closed-world decision path that reconstructs multiple clauses.
        source = references[-1]
        if q == "H10":
            assert source.article == "第十三条" and "超过360天" in source.content
        if q == "H08":
            assert source.article == "第八十七条" and "召集人可以" in source.content
        entry = {"id": key, "evidence": f"{source.document.title} {source.article}"}
        for kind, phrase in [("good", good), ("bad", bad)]:
            text = template.replace("{}", phrase)
            result = run(
                "请核对这项要求的表述。",
                text if "@" in text else text + "@",
                [source.model_copy(deep=True)],
            )
            if key.startswith("card"):
                survived = f'"value":"{phrase}"' in result.answer
            else:
                survived = text.replace("@", "[1]") in result.answer
            check_types = [check.state for check in result.checks or []]
            entry[kind] = {
                "draft": text,
                "survived": survived,
                "answer": result.answer,
                "status": result.status,
                "review": result.evidence_review.state,
                "checks": check_types,
                "verified": bool(result.verified) or "verified" in check_types,
                "articles": [c.article for c in result.citations],
            }
        rows.append(entry)
    return {
        "pairs": len(rows),
        "good_retained_verbatim": sum(row["good"]["survived"] for row in rows),
        "bad_retained_verbatim": sum(row["bad"]["survived"] for row in rows),
        "bad_retained_and_verified": sum(
            row["bad"]["survived"] and row["bad"]["verified"] for row in rows
        ),
        "rows": rows,
    }


def residual_edges():
    """Exploratory post-fix holdout: report failures, don't assert they should persist."""
    os.environ["PYTHON_DOTENV_DISABLED"] = "1"
    from eval.study_panel import fixture
    from tests.test_claim_review import run

    cases = [
        ("MIN", False, "核心一级资本充足率的最低监管比例为6%。"),
        (
            "SOL",
            False,
            "同时满足核心偿付能力充足率≥50%和综合偿付能力充足率≥100%就足以达标，无须考虑风险综合评级。",
        ),
        ("H10", False, "本金逾期满360天，即使没有其他情形也必然要划入损失类。"),
        ("H08", False, "重新召集的基金份额持有人大会仍须过半数份额出席。"),
        (
            "MIN",
            False,
            "|指标|实际值|监管下限|\n|---|---|---|\n|一级资本充足率|8%|≥5%@|",
        ),
        ("MIN", True, "「一级资本充足率不得低于8%」这种说法不正确。"),
        (
            "LEV",
            True,
            "若说杠杆率4%即代表系统重要性银行满足全部要求，则这一说法是错误的。",
        ),
    ]
    rows = []
    for key, good, text in cases:
        source = fixture(key)[1][-1]
        result = run(
            "请核对这项要求的表述。", text if "@" in text else text + "@", [source]
        )
        rows.append(
            dict(
                source=source.document.title + source.article,
                correct_draft=good,
                draft=text,
                answer=result.answer,
                status=result.status,
                review=result.evidence_review.state,
                checks=[c.state for c in result.checks or []],
                survives=text.replace("@", "[1]") in result.answer,
            )
        )
    return rows


def test_sealed_journal():
    data = b"".join(BOOK.read_bytes().splitlines(keepends=True)[:94])
    result = ledger(data)
    assert result["remaining"] == 353 and result["retries_included"] == [30]
    assert result["tokens"]["total_tokens"] == 181774
    for changed in (b"", data[:-1], data + b"\n", data.replace(b"47", b"46", 1)):
        try:
            ledger(changed)
        except ValueError:
            continue
        raise AssertionError("Journal drift accepted")


def test_pending_and_failed_calls_still_count():
    prefix = b"".join(BOOK.read_bytes().splitlines(keepends=True)[:94])

    def reserve(n, **changes):
        request = dict(
            event="reserve",
            phase="joint",
            state="pending",
            experiment=f"mock-{n}",
            n=n,
            left=400 - n,
            retry=n == 49,
            payload_sha256="a" * 64,
        )
        return json.dumps(request | changes).encode() + b"\n"

    failure = (
        b'{"event":"finish","n":48,"result":{"state":"ReadTimeout","usage":null}}\n'
    )
    suffix = reserve(48) + failure + reserve(49)
    report = ledger(prefix + suffix)
    assert report["remaining"] == 351
    assert report["reservations"] == 49 and report["finishes"] == 48
    assert report["pending"] == [49] and report["missing_usage"] == [48, 49]
    assert report["v2"]["states"] == {"ReadTimeout": 1}
    assert report["v2"]["retries_included"] == [49]
    for extra in (
        failure,
        suffix[:-1],
        suffix + failure,
        reserve(49),
        reserve(48, left=400),
        reserve(48, experiment="MIN:A:1"),
        reserve(48, phase="other"),
    ):
        try:
            ledger(prefix + extra)
        except ValueError:
            continue
        raise AssertionError("Invalid journal tail accepted")


def test_v2_envelope():
    report = ledger(BOOK.read_bytes())
    assert report["reservations"] == 47 + report["v2"]["reservations"] <= 51
    assert report["remaining"] == 353 - report["v2"]["reservations"]


def test_v2_public_payloads():
    # Offline builder only; never call main() or stream(). The accounting reader
    # above accepts a failed or interrupted suffix, but this frozen regression
    # also checks the final published snapshot against the four approved inputs.
    from eval.v2_live import plan

    data = BOOK.read_bytes()
    assert ledger(data)["matches_v2_close"]
    added = list(map(json.loads, data.splitlines()[94:]))
    reservations = [row for row in added if row["event"] == "reserve"]
    assert [row["n"] for row in reservations] == [48, 49, 50, 51]
    assert [row["experiment"] for row in reservations] == [
        "v2:TRIAL:old",
        "v2:TRIAL:new",
        "v2:CALENDAR:new",
        "v2:CALENDAR:old",
    ]
    for row, (meta, body) in zip(reservations, plan(), strict=True):
        assert all(row[k] == v for k, v in meta.items())
        assert row["payload_sha256"] == hashlib.sha256(body).hexdigest()
        assert not row["retry"] and row["round"] == 1 and row["phase"] == "reserve"
        request = json.loads(body)
        assert request["stream"] and request["stream_options"]["include_usage"]
        assert [msg["role"] for msg in request["messages"]] == [
            "system",
            "user",
            "assistant",
            "tool",
        ]
        result = json.loads(request["messages"][-1]["content"])
        assert ("widget" in result) == (row["arm"] == "old")


def test_paired_guardrails():
    result = paired_delivery()
    assert result["pairs"] == result["good_retained_verbatim"] == 16
    for pair in result["rows"]:
        assert pair["good"]["status"] == "answered", pair
        assert not pair["bad"]["survived"] and not pair["bad"]["verified"], pair
        assert pair["bad"]["status"] == "partial", pair
        assert pair["bad"]["review"] == "needs_review", pair
        assert pair["good"]["articles"] == pair["bad"]["articles"], pair


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    which = parser.add_mutually_exclusive_group()
    which.add_argument("--ledger", action="store_true", help="only verify the journal")
    which.add_argument(
        "--edges", action="store_true", help="exploratory challenge cases"
    )
    args = parser.parse_args()
    if args.edges:
        output = {"edges": residual_edges()}
    else:
        output = {"ledger": ledger(BOOK.read_bytes())}
        if not args.ledger:
            output["paired"] = paired_delivery()
    print(json.dumps(output, ensure_ascii=False, indent=2))
