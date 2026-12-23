"""Check complete question coverage, summarize transport, export blind review input."""

import json
import random
from collections import Counter

from compute_metrics import EVAL_DIR, latency_stats, load_jsonl
from run_eval import verify_freeze_manifest


def main():
    verify_freeze_manifest()
    questions = load_jsonl(EVAL_DIR / "qa_eval_set.jsonl")
    records = load_jsonl(EVAL_DIR / "qa_raw_results.jsonl")
    answers = {r["question_id"]: r for r in records}
    expected = {q["question_id"] for q in questions}
    if len(records) != len(expected) or answers.keys() != expected:
        raise ValueError("Missing, extra or duplicate QA records")
    report = {
        "count": len(records),
        "success": sum(bool(r["success"]) for r in records),
        "protocol_failures": [
            r["question_id"] for r in records if r["protocol_failed"]
        ],
        "status": dict(Counter(r["status"] for r in records)),
        "with_citations": sum(bool(r["citations"]) for r in records),
        **{
            field: latency_stats(
                [r[field] for r in records if r["success"] and r[field] is not None]
            )
            for field in ("ttft_ms", "total_ms")
        },
    }
    history = {}
    cases = []
    for q in questions:
        r = answers[q["question_id"]]
        group = q.get("conversation_group")
        case = {
            k: q[k]
            for k in (
                "question",
                "reference_answer",
                "required_points",
                "forbidden_claims",
                "expected_behavior",
                "expected_sources",
                "as_of",
            )
        }
        case["previous_turns"] = list(history.get(group, []))
        case["answer"] = r["answer"]
        case["citations"] = r["citations"]
        if group:
            history.setdefault(group, []).append(
                {"question": q["question"], "answer": r["answer"]}
            )
        cases.append((q["question_id"], case))

    random.Random(20261223).shuffle(cases)
    mapping = {}
    with (EVAL_DIR / "blind_review.jsonl").open("w", encoding="utf-8") as out:
        for index, (qid, case) in enumerate(cases, 1):
            code = f"B{index:03}"
            mapping[code] = qid
            print(json.dumps({"case": code, **case}, ensure_ascii=False), file=out)
    for name, data in [("review_key", mapping), ("qa_transport", report)]:
        (EVAL_DIR / f"{name}.json").write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
