"""Independent stress audit of frozen A/B/C/D, not a retrieval simulation.

Run from backend with .venv/bin/python -m eval.study_blind_audit.
"""

import json
from collections import Counter, defaultdict
from datetime import date
from hashlib import sha256
from uuid import NAMESPACE_URL, uuid5

from app.schemas.search import SearchResponse, SearchResult
from eval import study_match_rules as rules
from eval.replay_search import load_pairs
from eval.study_blind_verify import HERE, verify
from eval.study_search_269100f import attach_confidence


def hit(c, i):
    # No ranks, raw scores or sorting signal. `score` required by SearchResult;
    # assert invariance to replacing the unused placeholder below.
    return SearchResult(
        chunk_id=i,
        ordinal=i,
        score=0,
        dense_rank=None,
        dense_score=None,
        keyword_rank=None,
        keyword_score=None,
        chapter="",
        section="",
        heading="",
        article=c["article"],
        content=c["text"],
        page_start=None,
        page_end=None,
        document=dict(
            id=uuid5(NAMESPACE_URL, c["title"]), title=c["title"], issuer=None
        ),
        version=dict(
            id=uuid5(NAMESPACE_URL, c["doc_id"]),
            effective_date=c["effective_date"],
            expiry_date=c["expiry_date"],
            validity_status=c["status"],
            source_url=None,
            document_number=None,
            version_note=None,
            published_date=None,
        ),
    )


def dev_mapping():
    data = []
    for row in load_pairs():
        if (row["source"], row["split"]) != ("archive", "dev") or row[
            "applicable"
        ] == "?":
            continue
        q = rules.Query(row["query"], date.fromisoformat(row["as_of"]), row["mode"])
        f = rules.features(q, SearchResult.model_validate(row["hit"]))
        data.append(
            (rules.bucket(f), row["support"] == "D" and row["applicable"] == "+")
        )
    assert len(data) == 45
    return rules.fit_ordinal(data)


def audit():
    verify()
    assert (
        sha256((HERE / "study_match_rules.py").read_bytes()).hexdigest()
        == "74091a338d95c06ed98e9db2f17ed74f96972f09e46e71b85d03a3fa49633cf1"
    )
    mapping = dev_mapping()
    mixed = defaultdict(list)
    dedup = {k: {} for k in ("same_text", "first", "last")}
    gaps = {}
    counters = {k: Counter() for k in "ABCD"}
    false_priority = defaultdict(list)
    version_cases = {}
    for row in map(json.loads, (HERE / "study_blind.jsonl").read_bytes().splitlines()):
        qid = row["id"]
        q = rules.Query(
            row["question"],
            date.fromisoformat(row["as_of"]),
            row["mode"],
            row["explicit_date"],
        )
        hits = [hit(c, i) for i, c in enumerate(row["candidates"], 1)]
        result = attach_confidence(
            SearchResponse(query=q.text, pipeline="no-retrieval", results=hits),
            as_of=q.day,
            temporal_mode=q.mode,
            explicit_date=q.explicit,
        )
        coverage = result.coverage
        if row["scope"] != "Full":
            gaps[qid] = coverage.gaps
        for c, h in zip(row["candidates"], hits, strict=True):
            a = rules.assess(q, h, mapping)
            assert a == rules.assess(q, h.model_copy(update={"score": 1.0}), mapping)
            assert result.results[h.ordinal - 1].confidence.model_dump() == a["A"]
            label = c["support"] + c["applicability"]
            grades = {k: a[k]["level"] for k in "ABC"}
            action = a["D"]["action"]
            grades["D"] = (
                "high"
                if action.startswith("优先")
                else "low"
                if action.startswith("弱")
                else "medium"
            )
            grades = {k: v[0] for k, v in grades.items()}
            for k, v in grades.items():
                counters[k][v + ":" + label] += 1
                if v == "h" and label != "DA":
                    false_priority[k].append(f"{qid}:{h.ordinal}:{label}")
            key = ":".join((qid, c["doc_id"], c["article"]))
            entry = (label, grades)
            dedup["same_text"][key, c["text"]] = entry
            dedup["first"].setdefault(key, entry)
            dedup["last"][key] = entry
            mixed[key].append(
                [h.ordinal, label, a["A"]["score"], "".join(grades.values())]
            )
            if (
                qid in {"Z18", "Z19", "Z20", "Z21", "Z23", "Z25"}
                and c["support"] == "D"
            ):
                version_cases[key] = [
                    label,
                    a["A"]["score"],
                    a["D"]["date"],
                    "".join(grades.values()),
                ]
    sensitivity = {}
    for method, entries in dedup.items():
        values = entries.values()
        sensitivity[method] = {
            "n": len(values),
            "DA": sum(label == "DA" for label, _ in values),
            "high_DA_and_all_high": {
                k: [
                    sum(g[k] == "h" and label == "DA" for label, g in values),
                    sum(g[k] == "h" for _, g in values),
                ]
                for k in "ABCD"
            },
        }
    return dict(
        mapping=mapping,
        dedup_sensitivity=sensitivity,
        grades=counters,
        non_DA_high=false_priority,
        repeated_article={k: v for k, v in mixed.items() if len(v) > 1},
        observed_gaps_on_incomplete_sets=gaps,
        version_cases=version_cases,
    )


if __name__ == "__main__":
    print(json.dumps(audit(), ensure_ascii=False, indent=2))
