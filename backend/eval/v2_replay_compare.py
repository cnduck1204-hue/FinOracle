"""Summarize recorded panels. No provider, database or application imports."""

import json
import math
import sys
from pathlib import Path


def ms(rows):
    ordered = sorted(x for x in rows if x is not None)
    return dict(
        n=len(ordered),
        **{
            f"p{p}": ordered[math.ceil(p * len(ordered) / 100) - 1]
            for p in (50, 95)
            if ordered
        },
    )


def summarize(data):
    keys = data["columns"]
    cases = data["cases"]
    results = [r["result"] for r in cases.values()]
    raw = {
        k: [dict(zip(keys, m, strict=True)) for m in r["ms"]] for k, r in cases.items()
    }
    assert all(len(rows) == data["repeats"] for rows in raw.values())
    assert all(
        data["ms"][key] == ms(row[key] for rows in raw.values() for row in rows)
        for key in keys
    )
    assert not data["real_tokens"] and not data["real_requests"]
    usage = [
        r["archived_draft"]["usage"] for r in cases.values() if "archived_draft" in r
    ]
    approved = [v for v in cases.values() if v["expected_widget"]]
    match = [v for v in approved if v["result"]["widget"] == v["expected_widget"]]
    unintended = [
        k
        for k, v in cases.items()
        if v["result"]["widget"] not in (None, v["expected_widget"])
    ]
    return {
        "timing": data["ms"],
        "same_route_component": ms(
            t["component"] for k in ("QUOTE", "H01", "H08") for t in raw[k]
        ),
        "routes_total": ms(t["total"] for k in ("SPACED", "BATCH") for t in raw[k]),
        "component_to_done": ms(
            round(t["done"] - t["component"], 3)
            for k, rows in raw.items()
            if cases[k]["result"]["live_widget"]
            for t in rows
        ),
        "quality": {
            field: [
                sum(r[field] is True for r in results),
                sum(r[field] is not None for r in results),
            ]
            for field in ("target", "conditions", "contained", "cites_all")
        },
        "references": sum(len(r["references"]) for r in results),
        "widget_hits": [len(match), len(approved)],
        "unexpected_widgets": unintended,
        "negative_n": len(cases) - len(approved),
        "live_widgets": [k for k, v in cases.items() if v["result"]["live_widget"]],
        "trial_visible_and_expanded": [
            len(cases["TRIAL"]["result"][key])
            for key in (
                "facts",
                "allFacts" if "allFacts" in cases["TRIAL"]["result"] else "facts",
            )
        ],
        "execution": {
            key: sum(r.get(key, 0) for r in results)
            for key in (
                "model_steps",
                "tool_steps",
                "preview_count",
                "contract_bytes",
                "receipt_bytes",
            )
        },
        "archived_tokens": {
            key: sum(u[key] for u in usage)
            for key in ("prompt_tokens", "completion_tokens")
        },
    }


def compare(before, legacy, after):
    assert before["panel_sha256"] == legacy["panel_sha256"] == after["panel_sha256"]
    assert (
        not before["header"]
        and not legacy["header"]
        and after["header"] == "preview-v2"
    )
    assert legacy["app_sha256"] == after["app_sha256"]
    assert legacy["frontend_sha256"] == after["frontend_sha256"]
    assert before["cases"].keys() == legacy["cases"].keys() == after["cases"].keys()
    for name, case in after["cases"].items():
        old, plain = (d["cases"][name] for d in (before, legacy))
        assert old["question"] == plain["question"] == case["question"]
        assert (
            old["expected_widget"]
            == plain["expected_widget"]
            == case["expected_widget"]
        )
        assert plain["result"] == dict(case["result"], live_widget=None), name
    return {
        a: summarize(d)
        for a, d in zip(
            ("before", "legacy", "after"), (before, legacy, after), strict=True
        )
    }


if __name__ == "__main__":
    directory = (
        Path(sys.argv[1])
        if len(sys.argv) > 1
        else Path(__file__).resolve().parents[2] / "docs/finoracle-study/v2"
    )
    print(
        json.dumps(
            compare(
                *(
                    json.loads((directory / f"replay-{name}.json").read_text())
                    for name in ("before", "legacy", "after")
                )
            ),
            indent=2,
        )
    )
