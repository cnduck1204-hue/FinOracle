"""Recreate the UI-only benchmark; no database, service, transport or model."""

import json
import sys
from pathlib import Path

import pymupdf

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.agent.calculator import CalculateArguments, calculate_regulatory_ratio


def source(key, start, end):
    path = next((ROOT / "data/regulations").glob(key + "_*"))
    if path.suffix == ".pdf":
        with pymupdf.open(path) as doc:
            pages = "".join(
                "".join(doc[i].get_text().split()) for i in range(start - 1, end)
            )
            content = pages[pages.index("第三十条") : pages.index("第五章")]
    else:
        content = "\n".join(path.read_text().splitlines()[start - 1 : end])
    return {"file": path.name, "start": start, "end": end, "content": content}


sources = {
    f"B02-{n}": source("B02", first, last)
    for n, first, last in [
        (5, 17, 25),
        (6, 27, 47),
        (26, 135, 141),
        (27, 143, 145),
        (30, 161, 165),
        ("end", 1381, 1381),
    ]
}
sources.update(
    {
        "B03": source("B03", 7, 7),
        "G05": source("G05", 4, 5),
        "I02": source("I02", 35, 43),
        "S05": source("S05", 663, 669),
        "B04-12": source("B04", 73, 79),
        "B04-13": source("B04", 81, 87),
    }
)
questions = {}
for name in ["finoracle_pareto", "finoracle_bench"]:
    for line in (ROOT / "backend/eval" / f"{name}.jsonl").read_text().splitlines():
        row = json.loads(line)
        if row["id"] in [
            "H01",
            "H04",
            "H08",
            "H09",
            "H10",
            "H11",
            "ULT-QA-15",
            "ULT-QA-18",
            "FO-EX-02",
        ]:
            questions[row["id"]] = row.get("question") or row["query"]
calc = calculate_regulatory_ratio(
    CalculateArguments(
        kind="capital_adequacy",
        cet1_capital=60,
        tier1_capital=80,
        total_capital=100,
        risk_weighted_assets=1000,
        unit="亿元",
    )
)
(HERE / "fixed.json").write_text(
    json.dumps(
        {"sources": sources, "questions": questions, "calc": calc},
        indent=2,
        ensure_ascii=False,
    )
    + "\n"
)

# Replay only the coordinator's four frozen public MIN:1 generations. No SDK.
from eval.study_panel import fixture, review

rows = [
    json.loads(row)
    for row in (ROOT / "docs/finoracle-study/requests.jsonl").read_text().splitlines()
]
question, refs, *_ = fixture("MIN")
assert len(refs) == 1
live = {"question": question, "source": refs[0].model_dump(mode="json"), "answers": {}}
for mode in "ABCD":
    entry = next(r for r in rows if r.get("experiment") == f"MIN:{mode}:1")
    data = next(
        r["result"] for r in rows if r.get("event") == "finish" and r["n"] == entry["n"]
    )
    assert data["state"] == "ok" and data.get("finish_reason") == "stop"
    result, _ = review("MIN", data["text"])
    live["answers"][mode] = result.model_dump(
        mode="json",
        include={"answer", "citations", "as_of", "checks", "evidence_review"},
    )
(HERE / "observed.json").write_text(
    json.dumps(live, indent=2, ensure_ascii=False) + "\n"
)
