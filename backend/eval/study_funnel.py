"""Offline funnel. From backend: python -m eval.study_funnel > eval/study_funnel.json.

Only git-tracked public evaluations, local source and synthetic cases. No models or DB.
"""

import argparse
import asyncio
import hashlib
import json
import re
import subprocess
from collections import Counter
from datetime import date
from pathlib import Path
from statistics import median
from unittest.mock import AsyncMock, patch
from uuid import UUID

from app.agent.calculator import CalculateArguments, calculate_regulatory_ratio
from app.agent.citations import CitationBuilder
from app.agent.context import ChatContext
from app.agent.delivery import TurnEvidence, deliver, split_stream_text
from app.schemas.chat import ChatReference, ChatRequest, ChatResponse
from app.schemas.search import SearchDocument, SearchVersion

EVAL = Path(__file__).resolve().parent
ROOT = EVAL.parents[1]
PRO = "e21d9dafb3e3826390cbfcbb7dd3bcf56b97a31d"
AB = "6951e7bd00a6f47c66024352094135c25343a2c7"
# Manual task-affordance annotations, never used in routing or selection.
LABELS = {
    "metric-cards": "FO-EX-01 FO-EX-02",
    "tier-list": "FO-EX-03 FO-MA-02",
    "checklist": "FO-MA-04 FO-MA-07 FO-EXT-06 ULT-QA-09 ULT-QA-47",
    "version-diff": "FO-TV-02 ULT-QA-14",
    "timeline": "ULT-QA-15",
    "calculator": "FO-EXT-04 ULT-QA-18",
    "deadline": "FO-EXT-14 ULT-QA-20",
    "quiz": "FO-EXT-16",
    "table": (
        "FO-MA-01 FO-MA-03 FO-MA-06 FO-MA-08 FO-MA-09 FO-CR-05 FO-CR-08 "
        "FO-EXT-02 FO-EXT-03 FO-EXT-11 FO-EXT-13 ULT-QA-02 ULT-QA-03 ULT-QA-06 "
        "ULT-QA-08 ULT-QA-10 ULT-QA-12 ULT-QA-19 ULT-QA-29 ULT-QA-30 ULT-QA-33 "
        "ULT-QA-34 ULT-QA-36 ULT-QA-37 ULT-QA-38 ULT-QA-50 "
        "H02 H04 H06 H07 H10 H12 H13"
    ),
}


def counts(values):
    return dict(sorted(Counter(values).items()))


def digest(data):
    return hashlib.sha256(data).hexdigest()


def pool():
    index, files = {}, {}
    for name in [
        "bench",
        "extended_bench",
        "v2_suite",
        "v3_stress",
        "ultimate_bench",
        "pareto",
    ]:
        path = EVAL / f"finoracle_{name}.jsonl"
        rows = [
            json.loads(line) for line in path.read_text().splitlines() if line.strip()
        ]
        ids = []
        for row in rows:
            if row.get("track", "qa") != "qa":
                continue
            query = row.get("query", row.get("question"))
            ids.append(row["id"])
            index.setdefault(query, []).append(row["id"])
        files[name] = dict(
            total=len(rows), qa=len(ids), sha256=digest(path.read_bytes())
        )
    labels = {key: val for val, keys in LABELS.items() for key in keys.split()}
    assert len(labels) == sum(len(x.split()) for x in LABELS.values())
    assert not labels.keys() - {key for ids in index.values() for key in ids}
    mapping = {}
    for query, ids in index.items():
        selected = {labels[i] for i in ids if i in labels}
        assert len(selected) <= 1
        mapping[query] = next(iter(selected), "text")
    grouped = {
        v: [ids for q, ids in index.items() if mapping[q] == v]
        for v in sorted(set(mapping.values()))
    }
    return dict(
        files=files, unique=len(index), counts=counts(mapping.values()), groups=grouped
    ), mapping


def archived(commit, suffix):
    data = subprocess.check_output(
        ["git", "show", f"{commit}:backend/eval/results_{suffix}.json"], cwd=ROOT
    )
    return json.loads(data)


def other_branch():
    data = archived(AB, "live_ab_20261216")

    def stats(arm):
        rows = [v[arm] for v in data if v.get(arm)]
        return dict(
            n=len(rows),
            widget_array=sum(bool(x.get("widgets")) for x in rows),
            inline_ui=sum("```ui:" in (x.get("answer") or "") for x in rows),
            core_pass=sum(bool(x["core_pass"]) for x in rows),
            mobile_height_median=median(x["mobile"]["height"] for x in rows),
            mobile_overflow=[
                v["id"] for v in data if v.get(arm) and v[arm]["mobile"]["overflow"]
            ],
            desktop_card_source_groups=sum(
                x["desktop"]["card_source_groups"] for x in rows
            ),
        )

    return {k: stats(k) for k in ["old", "new", "old-retry", "new-retry"]}


def history(mapping):
    rows = []
    for row in archived(PRO, "pro_qa")["details"]:
        rows.append(
            dict(
                id=row["id"],
                track="qa",
                target=mapping.get(row["query"]),
                failed=row["protocol_failed"],
                answer=row["answer"],
            )
        )
    for session in archived(PRO, "pro_multiturn")["sessions"]:
        for row in session["turns"]:
            rows.append(
                dict(
                    id=f"{session['id']}:{row['turn']}",
                    track="mt",
                    target=None,
                    failed=row["protocol_failed"],
                    answer=row["answer"],
                )
            )
    return rows


def summarize(rows):
    blocks = [b for row in rows for b in row["blocks"]]
    return dict(
        n=len(rows),
        failed=sum(row["failed"] for row in rows),
        nonempty=sum(row["chars"] > 0 for row in rows),
        ui_rows=sum(row["ui_marker"] for row in rows),
        complete_rows=sum(bool(row["blocks"]) for row in rows),
        ssr_rows=sum(bool(row["completed"]) for row in rows),
        kinds=counts(b["kind"] for b in blocks),
        blocks=len(blocks),
        json=sum(b["json"] for b in blocks),
        parsed=sum(b["parsed"] for b in blocks),
        ssr_blocks=sum(len(row["completed"]) for row in rows),
        preview_blocks=sum(len(row["preview"]) for row in rows),
        tables=sum(row["table"] for row in rows),
        table_and_widget=sum(row["table"] and bool(row["blocks"]) for row in rows),
    )


async def controls():
    # Synthetic source supplied at the same boundary as tests/test_evidence_delivery.py.
    source = ChatReference(
        chunk_id=1,
        document=SearchDocument(id=UUID(int=1), title="示例办法", issuer=None),
        version=SearchVersion(
            id=UUID(int=2),
            document_number="示例令第1号",
            version_note=None,
            published_date=None,
            effective_date=date(2025, 1, 1),
            validity_status="effective",
            source_url=None,
        ),
        chapter="",
        section="",
        article="第六条",
        heading="",
        page_start=None,
        page_end=None,
        content="银行可以在15日内申请，限额50万元，比例为8%。",
    )
    result = calculate_regulatory_ratio(
        CalculateArguments(kind="overdue_classification", overdue_days=91)
    )
    calc = json.dumps(result["widget"], ensure_ascii=False)
    cases = {
        "good_metric": ("metric-cards", '{"items":[{"label":"比例","value":"8%"}]}'),
        "wrong_metric": ("metric-cards", '{"items":[{"label":"比例","value":"9%"}]}'),
        "lost_row": (
            "metric-cards",
            '{"items":[{"label":"比例","value":"8%"},{"label":"限额"}]}',
        ),
        "wrong_type": ("metric-cards", '{"items":[{"label":"比例","value":8}]}'),
        "broken_json": ("metric-cards", '{"items":'),
        "bad_alias": (
            "metric-cards",
            '{"items":[{"label":"比例","value":"8%","sub":"[[e0000000000000000]]"}]}',
        ),
        "unknown": ("unknown", "{}"),
        "bound_calc": ("calculator", calc),
        "unbound_calc": ("calculator", calc),
        "unbound_diff": (
            "version-diff",
            '{"items":[{"article":"第六条","old_text":"甲","new_text":"乙"}]}',
        ),
    }
    records = []
    for name, (kind, payload) in cases.items():
        context = ChatContext(as_of=date(2026, 1, 1))
        evidence = TurnEvidence()
        evidence.record({"evidence": context.add_evidence([source])})
        if name == "bound_calc":
            evidence.record(result)
        prose = f"第六条规定比例为8%。[[{evidence.by_original[1]}]]"
        draft = f"{prose}\n\n```ui:{kind}\n{payload}\n```"
        with patch.object(
            CitationBuilder, "load_sources", AsyncMock(return_value={1: source})
        ):
            _, response = await deliver(
                draft, ChatRequest(question="申请条件"), context, evidence, None
            )
        assert ChatResponse.model_validate_json(response.model_dump_json()) == response
        records.append(
            dict(
                id=name,
                answer=response.answer,
                status=response.status,
                review=response.evidence_review.state,
                checks=len(response.checks or []),
                refs=len(response.citations),
                draft_visible="```ui:" in split_stream_text(draft)[0],
                partial_visible="```ui:" in split_stream_text(draft[:-3])[0],
                wrong_value_retained="9%" in response.answer,
                kept_prose="第六条规定比例为8%" in response.answer,
            )
        )
    return records


def observed_panel():
    """Read ONLY the first frozen 28 coordinator requests. Never import the network runner."""
    from eval.study_panel import review

    lines = (
        (ROOT / "docs/finoracle-study/requests.jsonl")
        .read_bytes()
        .splitlines(keepends=True)[:56]
    )
    rows = [json.loads(line) for line in lines]
    requests = {r["n"]: r for r in rows if r["event"] == "reserve"}
    outcomes = {r["n"]: r["result"] for r in rows if r["event"] == "finish"}
    assert requests.keys() == outcomes.keys() == set(range(1, 29))
    records = []
    for n, r in requests.items():
        result = outcomes[n]
        text = result["text"]
        resp = review(r["question"], text)[0] if text.strip() else None
        records.append(
            dict(
                n=n,
                id=r["experiment"],
                arm=r["arm"],
                finish=result["finish_reason"],
                raw_text=bool(text.strip()),
                raw_ui="ui:" in text,
                intent=bool(re.search(r"\n\[metrics\]\s*$", text)),
                answer=resp.answer if resp else "",
                review=resp.evidence_review.state if resp else None,
                status=resp.status if resp else None,
                refs=len(resp.citations) if resp else 0,
            )
        )
    summary = {}
    for arm in "ABCD":
        subset = [r for r in records if r["arm"] == arm]
        obs = [outcomes[r["n"]] for r in subset]
        summary[arm] = dict(
            n=len(subset),
            raw_text=sum(r["raw_text"] for r in subset),
            raw_ui=sum(r["raw_ui"] for r in subset),
            intent=sum(r["intent"] for r in subset),
            prompt_tokens=sum(x["usage"]["prompt_tokens"] for x in obs),
            completion_tokens=sum(x["usage"]["completion_tokens"] for x in obs),
            median_ms=median(x["total_ms"] for x in obs),
        )
    return dict(
        ledger_prefix_sha256=digest(b"".join(lines)), rows=records, summary=summary
    )


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument(
        "--without-archives",
        action="store_true",
        help="Use on shallow clones missing the backup branch",
    )
    local = args.parse_args().without_archives
    inventory, mapping = pool()
    previews = [
        r["answer_preview"]
        for r in json.loads((EVAL / "results_e2e.json").read_text())["details"]
    ]
    hist = [] if local else history(mapping)
    samples = asyncio.run(controls())
    observed = observed_panel()
    all_rows = hist + samples + observed["rows"]
    answers = [row.pop("answer") for row in all_rows]
    js = json.loads(
        subprocess.check_output(
            ["node", str(EVAL / "study_funnel.mjs")],
            cwd=ROOT / "frontend",
            text=True,
            input=json.dumps(answers, ensure_ascii=False),
        )
    )
    for row, text, rendered in zip(all_rows, answers, js.pop("archived"), strict=True):
        row.update(
            ui_marker="ui:" in text,
            chars=len(text),
            table=bool(re.search(r"(?m)^\s*\|?\s*:?-{3,}:?\s*\|", text)),
            **rendered,
        )
    subsets = {
        "qa": [x for x in hist if x["track"] == "qa"],
        "mt": [x for x in hist if x["track"] == "mt"],
    }
    for target in ("text", "table", "component"):
        subsets[target] = [
            x
            for x in hist
            if (x["target"] if x["target"] in {None, "table", "text"} else "component")
            == target
        ]
    assert not any(x["partial_visible"] for x in samples)
    assert all(x["kept_prose"] and x["refs"] == 1 for x in samples)
    inputs = [
        "backend/app/agent/context.py",
        "backend/app/agent/delivery.py",
        "backend/eval/results_e2e.json",
        "frontend/src/components/ChatWidgets.tsx",
        "frontend/src/components/ChatAnswer.tsx",
    ]
    out = dict(
        sha256={p: digest((ROOT / p).read_bytes()) for p in inputs},
        pool=inventory,
        preview=dict(
            n=len(previews),
            at_cap=sum(len(p) == 140 for p in previews),
            ui=sum("ui:" in p for p in previews),
        ),
        archive=None
        if local
        else dict(
            pro=PRO,
            ab=AB,
            previous=other_branch(),
            summary={k: summarize(v) for k, v in subsets.items()},
            ui=[x for x in hist if x["ui_marker"] or x["completed"]],
            missing_or_failed=[x["id"] for x in hist if x["failed"] or not x["chars"]],
            matched={
                k: [x["id"] for x in subsets[k]] for k in ("component", "table", "text")
            },
        ),
        observed=observed,
        delivery=samples,
        **js,
    )
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
