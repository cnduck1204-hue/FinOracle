"""Post-hoc audit prototype. Never clears a flag or signs the draft.

Surface the *entire* fingerprinted article as a separate reading aid when
model prose is unreliable. Mock re-read is only valid for these public fixtures.
"""

import json
import re
import unicodedata
from copy import deepcopy

from app.agent.articles import ArticleArguments
from app.agent.citations import CitationBuilder
from app.agent.regulatory_evidence import _EDITIONS, verified_basis
from app.agent.verified_lookup import _compose
from eval.study_live import BOOK, journal
from eval.study_panel import fixture, review


def notice(answer):
    # A self-conflicting boundary is a reason to re-read, not automatic proof
    # of a false conclusion. Do not strip warnings for quotations or negations.
    text = "".join(unicodedata.normalize("NFKC", answer).replace("**", "").split())
    return bool(
        re.search(
            r"(?:不得低于|不低于|不少于|至少|≥)\d+(?:\.\d+)?%?\([^()]{0,12}不(?:含|包括)等(?:于|号)\)",
            text,
        )
    )


def excerpt(refs, context, evidence):
    if len(refs) != 1 or len(evidence.by_original) != 1:
        return None
    (r,) = refs
    if r.document.title not in _EDITIONS or {r.chunk_id} != set(evidence.by_original):
        return None
    if (
        len(evidence.by_alias) != 1
        or evidence.by_alias.get(evidence.by_original[r.chunk_id]) != r.chunk_id
        or evidence.sources.keys() != evidence.by_alias.keys()
    ):
        return None
    if not verified_basis(
        r.document.title, (r.article,), evidence.sources, context.as_of
    ):
        return None
    view = _compose(
        ArticleArguments(document=r.document.title, article=r.article),
        None,
        CitationBuilder(context, None, None),
        {r.chunk_id: r},
        evidence,
        context,
        {},
    )
    if not view:
        return None
    quoted, checks = view
    assert not quoted.verified.metrics and checks[0].state == "verified"
    assert quoted.text.endswith(
        "\n".join("> " + line for line in r.content.strip().splitlines())
    )
    return dict(
        text=quoted.text, scope=checks[0].detail, source=r.model_dump(mode="json")
    )


def main():
    with journal(BOOK) as (rows, _):
        frozen = rows[:28]
    # The baseline identified these five affected drafts. Replay the same
    # cohort even when a new delivery guard now preserves the correct terms.
    baseline = json.loads((BOOK.parent / "fallback.json").read_text())
    selected = {item["n"] for item in baseline}
    outputs = []
    for r in frozen:
        if r["finish_reason"] != "stop":
            continue
        q = r["question"]
        response, _ = review(q, r["text"])
        if r["n"] not in selected:
            continue
        _, refs, context, ev = fixture(q)
        view = excerpt(refs, context, ev)
        if not view:
            continue
        for mapping in ("by_alias", "by_original", "sources"):
            altered = deepcopy(ev)
            pairs = getattr(altered, mapping)
            pairs[next(iter(pairs)) if mapping != "sources" else "extra"] = "broken"
            assert excerpt(refs, context, altered) is None
        assert excerpt([], context, ev) is None
        assert excerpt(refs + refs, context, ev) is None
        for field, value in [
            ("expiry_date", context.as_of),
            ("validity_status", "unknown"),
            ("version_note", "changed"),
        ]:
            altered = deepcopy(refs)
            setattr(altered[0].version, field, value)
            assert excerpt(altered, context, ev) is None
        altered = deepcopy(refs)
        altered[0].content += "附加句"
        assert excerpt(altered, context, ev) is None
        outputs.append(
            dict(
                n=r["n"],
                warning="请对照原文核查，本段不判定业务是否达标。",
                conflict=notice(response.answer),
                current=response.answer,
                reading_aid=view,
            )
        )
    assert [r["n"] for r in outputs] == [5, 9, 10, 11, 12]
    assert all(
        all(
            k in r["reading_aid"]["text"]
            for k in ("同时", "50%", "100%", "B类", "任意一项")
        )
        for r in outputs[1:]
    )
    assert [item["reading_aid"] for item in outputs] == [
        item["reading_aid"] for item in baseline
    ]
    assert not notice("杠杆率不得低于4%（含等于）")
    assert notice("至少5%（不包括等号）")
    assert not notice("不得低于4%，但不含等于。")  # documented miss
    assert notice("错误说法：“不得低于4%（不含等于）”")  # documented false alert
    print(json.dumps(outputs, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
