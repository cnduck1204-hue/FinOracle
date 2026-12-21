"""Offline contract and regression tests. No network, model, cache or store clients."""

from collections import Counter
from datetime import date

import pytest

from eval import study_match as study
from eval import study_match_inputs as data
from eval import study_match_rules as rules


@pytest.fixture(scope="module")
def cases():
    rows = data.load()
    mapping = study.fit(rows)["mapping"]
    return study.replay(rows, mapping)


def test_partition_and_fit(cases):
    assert Counter(x["group"] for x in cases) == {
        "archive/dev": 50,
        "archive/holdout": 50,
        "stress/dev": 24,
        "stress/holdout": 24,
        "pro/graph-hybrid": 33,
        "pro/graph-hybrid-rerank": 6,
        "blind": 78,
    }

    def titles(blind):
        return {
            x["hit"].document.title for x in cases if (x["group"] == "blind") == blind
        }

    assert not titles(False) & titles(True)
    training = [x for x in cases if x["group"] == "archive/dev"]
    assert study.fit(training) == study.fit(cases)
    assert study.fit(cases)["mapping"] == ["low", "low", "medium"]
    assert len(study.by_query(cases)) == 73


def test_provenance_and_missing_signals(cases):
    pro = [x["hit"] for x in cases if x["group"].startswith("pro/")]
    assert (
        sum(h.dense_score is not None and h.keyword_rank is not None for h in pro) == 38
    )
    assert sum(h.graph_rank is not None for h in pro) == 1
    assert sum(h.rerank_score is not None for h in pro) == 6
    assert all(
        h.keyword_score is None and h.rerank_score_domain == "unknown" for h in pro
    )
    for row in cases:
        if row["group"] == "blind":
            assert (
                row["hit"].score is None and row["output"]["features"]["strength"] == 0
            )
        if row["group"] == "blind" or row["group"].startswith("archive/"):
            assert row["bands"] == row["no_routes"]


def test_pro_recompute_rrf_from_observed_ranks_only(cases):
    # Arithmetic provenance check; never a feature and never a raw RRF observation.
    observed = [
        row["hit"]
        for row in cases
        if row["group"] == "pro/graph-hybrid"
        and row["hit"].retrieval_source == "primary"
    ]
    assert len(observed) == 32
    for h in observed:
        rrf = sum(1 / (60 + rank) for rank in (h.dense_rank, h.keyword_rank))
        weight = {"effective": 1.03, "repealed": 0.75}[h.version.validity_status]
        assert round(rrf * weight, 4) == h.score


def test_compared_bands_and_scope(cases):
    s = study.summary(cases, study.fit(cases))["sets"]
    assert [s["blind"][m]["chunk"]["high_DA"] for m in "ABCD"] == [
        [9, 16],
        [8, 11],
        [0, 0],
        [7, 10],
    ]
    assert [s["pro"][m]["chunk"]["high_DA"] for m in "ABCD"] == [
        [7, 9],
        [1, 3],
        [0, 0],
        [1, 1],
    ]
    assert s["blind"]["advisory"]["missing_silent"] == 6
    assert s["blind"]["A"]["none_with_high"] == [3, 4]  # Unknown Z25 is not a negative.
    assert s["archive"]["A"]["chunk"]["wrong_in_high"] == [0, 9]
    assert s["archive"]["A"]["chunk"]["worst_in_high"] == [2, 9]
    assert s["pro/once"]["A"]["chunk"]["n"] == 33


def test_not_combining_label_with_score_from_other_fragment(cases):
    rows = study.by_query(cases)["Z15"]
    assert rows[0]["label"] == "BX" and rows[2]["label"] == "DA"
    assert study.article_key(rows[0]) == study.article_key(rows[2])
    result = study.hit_stats(rows, "A")
    assert result["representative"]["high_DA"] == [0, 1]
    assert result["distinct_DA_coverage"] == [1, 1]
    assert result["distinct_wrong_any"] == 1
    assert rows[0]["output"]["D"]["action"].startswith("优先")  # unresolved failure


def test_time_guards_not_support(cases):
    q = study.by_query(cases)
    for name in ("Z18", "Z19"):
        for x in q[name]:
            if x["label"] in ("DA", "DX"):
                assert x["output"]["A"]["score"] == (96 if x["label"] == "DA" else 54)
    assert q["Z10"][2]["label"] == "DA" and q["Z10"][2]["bands"]["D"] == "low"
    assert q["Z05"][0]["label"] == "BA" and q["Z05"][0]["bands"]["D"] == "high"


def test_observable_reasons_for_formula_and_ocr_gaps(cases):
    exact = study.by_query(cases)["FO-EX-02"][0]
    for body in ("", "�", "目录", "公式如下："):
        changed = exact["hit"].model_copy(update={"content": body})
        v = rules.assess(exact["q"], changed, study.fit(cases)["mapping"])
        assert v["features"]["checks"] and study.levels(v)["D"] != "high"
        if body in ("�", "公式如下："):
            assert v["A"]["score"] == 96


def test_future_repealed_and_uncertain_modes(cases):
    exact = study.by_query(cases)["FO-EX-02"][0]
    h = exact["hit"]
    changed = h.model_copy(
        update={
            "version": h.version.model_copy(
                update={"validity_status": "not_yet_effective"}
            )
        }
    )
    for mode in ("upcoming", "current"):
        q = rules.Query(exact["q"].text, date(2023, 12, 31), mode, True)
        result = rules.assess(q, changed, study.fit(cases)["mapping"])
        assert study.levels(result)["D"] != "high"
        assert result["A"]["score"] == (96 if mode == "upcoming" else 54)
    unknown = study.by_query(cases)["FO-EX-07"][0]
    assert unknown["temporal_note"] == "时效待核对"
    assert unknown["bands"]["A"] == "high" and unknown["bands"]["D"] == "medium"
