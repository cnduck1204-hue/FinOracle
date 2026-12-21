"""Post-study regression on exactly the original public sample. No model calls.

Run from backend: .venv/bin/python -m eval.study_update
"""

import json
from collections import Counter
from pathlib import Path

from app.schemas.search import SearchResponse
from app.services.search_match import attach_confidence
from eval import study_match as study
from eval import study_match_inputs as data
from eval.study_panel import review

ROOT = Path(__file__).resolve().parents[2] / "docs/finoracle-study"


def scores():
    original = list(
        map(json.loads, (ROOT / "match-raw.jsonl").read_text().splitlines())
    )
    rows = data.load()
    old = study.replay(rows, study.fit(rows)["mapping"])
    assert [json.loads(json.dumps(study.raw(r), default=str)) for r in old] == original
    stats = {"before": Counter(), "after": Counter()}
    changes = []
    batches = study.by_query(old)
    for qid, entries in batches.items():
        q = entries[0]["q"]
        hits = [x["hit"] for x in entries]
        response = SearchResponse(
            query=q.text, pipeline=entries[0]["pipeline"], results=hits
        )
        real = attach_confidence(
            response, as_of=q.day, temporal_mode=q.mode, explicit_date=q.explicit
        )
        for row, hit in zip(entries, real.results, strict=True):
            assert hit.model_copy(
                update={"confidence": None, "temporal_note": None}
            ) == row["hit"].model_copy(
                update={"confidence": None, "temporal_note": None}
            )
            before, after = row["output"]["A"], hit.confidence.model_dump()
            label = row["label"]
            for which, value in [("before", before), ("after", after)]:
                band = value["level"]
                stats[which][band] += 1
                stats[which][
                    band
                    + "_"
                    + (
                        "direct_applicable"
                        if label == "DA"
                        else "uncertain"
                        if label == "DU"
                        else "other"
                    )
                ] += 1
            if before != after:
                changes.append(
                    dict(
                        id=qid,
                        position=row["pos"],
                        label=label,
                        article=hit.article,
                        before=before,
                        after=after,
                    )
                )
    return dict(groups=len(batches), pairs=len(rows), stats=stats, changes=changes)


def delivery():
    records = list(map(json.loads, (ROOT / "requests.jsonl").read_text().splitlines()))
    names = {x["n"]: x["question"] for x in records if x["event"] == "reserve"}
    out = []
    for x in records:
        if (
            x["event"] != "finish"
            or x["n"] > 28
            or x["result"]["finish_reason"] != "stop"
        ):
            continue
        n = x["n"]
        answer, _ = review(names[n], x["result"]["text"])
        assert answer.citations
        if n == 5:
            assert "不含等于" not in answer.answer and "附加杠杆率" in answer.answer
            assert answer.status == "partial"
        if names[n] == "SOL":
            assert all(
                token in answer.answer
                for token in ["同时", "50%", "100%", "B类及以上", "任意一项"]
            )
        out.append(
            dict(
                n=n,
                status=answer.status,
                citations=len(answer.citations),
                review=answer.evidence_review.state,
            )
        )
    assert len(out) == 26
    return out


if __name__ == "__main__":
    print(
        json.dumps(
            dict(search=scores(), delivery=delivery()), ensure_ascii=False, indent=2
        )
    )
