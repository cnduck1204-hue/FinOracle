"""Join public provider observations and local ASGI checkpoints; no network."""

import json
import re
from collections import Counter
from statistics import median

from eval.study_live import BOOK, PLAN, journal


def bound(text):
    # Only for the fixed MIN fixture. Ordered, explicit floors with units, then
    # local article marker. Does not verify any trailing claims or applicability.
    return (
        re.search(
            r"核心一级资本充足率不得低于5%[，；。]一级资本充足率不得低于6%[，；。]资本充足率不得低于8%\s*\[\[e0000000000000001\]\]",
            text,
        )
        is not None
    )


def stats(values):
    values = sorted(x for x in values if x is not None)
    if not values:
        return {"n": 0}

    def quantile(p):
        idx = p * (len(values) - 1)
        left = int(idx)
        return round(
            values[left]
            + (values[min(left + 1, len(values) - 1)] - values[left]) * (idx - left),
            3,
        )

    return dict(
        n=len(values),
        p50=round(median(values), 3),
        p90=quantile(0.90),
        p95=quantile(0.95),
        maximum=values[-1],
    )


def cost(rows):
    return dict(
        calls=len(rows),
        usage=sum((Counter(x["usage"]) for x in rows), Counter()),
        first_delta_ms=stats(x["first_delta_ms"] for x in rows),
        first_content_ms=stats(x["first_content_ms"] for x in rows),
        total_ms=stats(x["total_ms"] for x in rows),
    )


def main():
    with journal(BOOK) as (rows, _):
        assert len(rows) == 47 and all(x["state"] == "ok" for x in rows)
    panel = rows[:28]
    timings = {}
    for r in rows:
        if r["question"] == "MIN" and r["finish_reason"] == "stop":
            timings[r["experiment"]] = next(
                (t for i, t in r["events"] if bound(r["text"][:i])), None
            )
    series = list(
        map(json.loads, (BOOK.parent / "joint-series.jsonl").read_text().splitlines())
    )
    out = dict(
        phases={k: cost([r for r in rows if r["phase"] == k]) for k in PLAN},
        fixed={k: cost([r for r in panel if r["arm"] == k]) for k in "ABCD"},
        fixed_common_stop={
            k: cost([r for r in panel if r["arm"] == k and r["question"] != "H10"])
            for k in "ABCD"
        },
        min_supported_prefix_ms=timings,
        min_supported_prefix=stats(timings.values()),
        joint={},
    )
    for arm in "RFQ":
        turns = [r for r in series if r["arm"] == arm]
        calls = [r for r in rows if r["phase"] == "joint" and r["arm"] == arm]
        assert len(turns) == 6 and all(x["restored"] for x in turns)
        assert all(
            x["citations"] == ["第二十六条"]
            and all(
                word in x["answer"]
                for word in (
                    "核心一级资本充足率不得低于5%",
                    "一级资本充足率不得低于6%",
                    "资本充足率不得低于8%",
                )
            )
            for x in turns
        )
        assert len(calls) == 6 * {"R": 2, "F": 1, "Q": 0}[arm]
        out["joint"][arm] = dict(
            provider=cost(calls),
            total_ms=stats(x["total_ms"] for x in turns),
            first_paragraph_ms=stats(
                next(t for k, t in x["sse"] if k == "paragraph") for x in turns
            ),
            steps_ms=[
                stats(x["models"][i] for x in turns)
                for i in range(len(turns[0]["models"]))
            ],
            tools_ms=stats(sum(x["tools"]) for x in turns),
            review_ms=stats(
                x["api"]["review_end"] - x["api"]["review_start"]
                for x in turns
                if "review_end" in x["api"]
            ),
            persist_to_return_ms=stats(
                x["total_ms"] - x["api"]["persist_start"] for x in turns
            ),
            needs_review=sum(x["review"]["state"] == "needs_review" for x in turns),
            checkpoints=stats(
                sum(k == "paragraph" for k, t in x["sse"]) for x in turns
            ),
        )
    paired = [
        {x["arm"]: x["total_ms"] for x in series if x["rep"] == i} for i in range(6)
    ]
    out["paired_savings_ms"] = {
        a + "-" + b: stats(p[a] - p[b] for p in paired) for a, b in ["RF", "FQ", "RQ"]
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
