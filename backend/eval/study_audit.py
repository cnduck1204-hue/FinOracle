"""Offline witness cases: run `python -B -m eval.study_audit` from backend.

Reuses the delivery tests' in-memory source loader; no server or model. These
are adversarial drafts, not observed model outputs or a representative sample.
"""

import json
import os

os.environ["PYTHON_DOTENV_DISABLED"] = "1"

from app.agent.verified_lookup import exact_request
from app.schemas.search import SearchResult
from app.services.search_match import compute_hit_confidence
from tests.test_claim_review import (
    BANK,
    FOLLOW,
    FUND,
    INSURANCE,
    QUESTIONS,
    RISK,
    TODAY,
    corpus,
    parse_case,
    run,
)

MIN = "《商业银行资本管理办法》第二十六条的最低资本要求是多少？"
LEV = "《商业银行资本管理办法》第三十条对杠杆率有何要求？"
SOL = "《保险公司偿付能力管理规定》第八条的达标条件有哪些？"
TRIPLE = "核心一级资本充足率、一级资本充足率和资本充足率的最低值分别为"
WRONG = "核心一级资本充足率不得低于6%。"


def replay():
    # The fixture constructs references from the checked-in regulations (OCR off).
    refs = corpus.__wrapped__()
    cap = [refs[BANK, "第二十六条"]]
    fund = [refs[FUND, s] for s in ("第八十六条", "第八十七条")]
    risk = [refs[RISK, s] for s in ("第十条", "第十一条", "第十二条", "第十三条")]
    out = []

    def check(name, query, sources, draft, verdict, *, changed=False):
        def change(items):
            # Only the in-memory copy reloaded for delivery is affected.
            items[0].version.expiry_date = TODAY

        answer = run(
            query,
            draft if "@" in draft else draft + "@",
            [r.model_copy(deep=True) for r in sources],
            before_delivery=change if changed else None,
        )
        checks = answer.checks or []
        listed = {c.number: c.article for c in answer.citations}
        assert all(set(c.citations) <= listed.keys() for c in checks)
        if verdict == "false":
            # Never promote a false statement to a verified positive.
            assert (
                not any(c.state == "verified" for c in checks)
                or draft.replace("@", "[1]") not in answer.answer
            )
        row = {
            "id": name,
            "query": query,
            "basis": [r.article for r in sources],
            "expired_on_reload": changed,
            "draft": draft,
            "draft_truth": verdict,
            "survives": draft.replace("@", "[1]") in answer.answer,
            "status": answer.status,
            "review": answer.evidence_review.model_dump(),
            "checks": [c.model_dump() for c in checks],
            "citations": listed,
            "answer": answer.answer,
        }
        out.append(row)
        return answer

    assert not exact_request(MIN) and not parse_case(MIN)
    good = check("MIN-ok", MIN, cap, TRIPLE + "5%、6%和8%。", "true")
    assert good.status == "answered" and "5%、6%和8%" in good.answer
    caught = check("MIN-explicit", MIN, cap, WRONG, "false")
    assert WRONG not in caught.answer and caught.status == "partial"
    check("MIN-swap", MIN, cap, TRIPLE + "6%、5%和8%。", "false")
    check(
        "MIN-card",
        MIN,
        cap,
        "资本充足率不得低于8%。@\n\n```ui:metric-cards\n"
        '{"items":[{"label":"资本充足率","value":"9%"}]}\n```',
        "false",
    )
    check("MIN-alias", MIN, cap, "核心一级资本充足率的最低标准是6%。", "false")
    check("MIN-boundary", MIN, cap, "核心一级资本充足率必须高于5%。", "false")
    check("MIN-sign", MIN, cap, "核心一级资本充足率不高于5%。", "false")
    check("MIN-scope", MIN, cap, "三项指标全部满足就代表该行完全合规。", "false")
    check(
        "LEV-exception",
        LEV,
        [refs[BANK, "第三十条"]],
        "系统重要性银行只要达到4%就无需满足任何附加要求。",
        "false",
    )
    check(
        "SOL-or",
        SOL,
        [refs[INSURANCE, "第八条"]],
        "核心偿付能力充足率不低于50%、综合偿付能力充足率不低于100%、"
        "风险综合评级在B类及以上，任意一项满足即为达标。",
        "false",
    )
    follow = check("FOLLOW", FOLLOW, cap, WRONG, "false")
    assert "核心一级资本充足率不得低于5%" in follow.answer
    expired = check("FOLLOW-expired", FOLLOW, cap, WRONG, "false", changed=True)
    assert expired.status == "partial" and not any(
        c.state == "verified" for c in expired.checks or []
    )
    for key, sources, n, draft, expected in [
        ("H08", fund, 1, "首次未达到份额门槛就必须重开。", "可以、并非必须"),
        (
            "H10",
            risk,
            2,
            "逾期达到360天已强制归为损失类。",
            "至少归为可疑类，所给条件未触发损失类",
        ),
    ]:
        partial = check(key + "-short", QUESTIONS[key], sources[-n:], draft, "false")
        full = check(key, QUESTIONS[key], sources, draft, "false")
        assert partial.status == "partial" and partial.checks[0].state == "insufficient"
        assert full.checks[0].state == "verified" and expected in full.answer

    # Display-only test. No retrieval took place: use null channels, never
    # infer them from a displayed score. The required sort key is unused.
    hit = SearchResult(
        **cap[0].model_dump(),
        ordinal=1,
        score=0,
        keyword_rank=None,
        keyword_score=None,
        dense_rank=None,
        dense_score=None,
    )
    match = compute_hit_confidence(hit, query=MIN, as_of=TODAY)
    assert match == compute_hit_confidence(
        hit.model_copy(update={"score": 1}), query=MIN, as_of=TODAY
    )
    return {
        "as_of": str(TODAY),
        "match_MIN_no_retrieval": match.model_dump(),
        "false_kept_linked": [
            r["id"]
            for r in out
            if r["draft_truth"] == "false"
            and r["survives"]
            and r["review"]["state"] == "linked"
            and not r["checks"]
        ],
        "rows": out,
    }


if __name__ == "__main__":
    print(json.dumps(replay(), ensure_ascii=False, indent=2))
