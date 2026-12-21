"""Read-only study: python eval/study_perf.py [--extract|--lab fresh.jsonl].

--extract requires local git history. Default only needs the checked in projections.
No requests or application imports; all clocks and missing values stay distinct.
"""

import argparse
import json
import subprocess
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DOC = ROOT / "docs/finoracle-study"
EVAL = ROOT / "backend/eval"
ARCHIVE = "6951e7bd00a6f47c66024352094135c25343a2c7"


def archived(name):
    return json.loads(
        subprocess.check_output(
            ["git", "show", f"{ARCHIVE}:backend/eval/results_{name}.json"], cwd=ROOT
        )
    )


def project():
    """Extract only numbers/classes from public historical evaluations."""
    for suite, group in [
        ("FO", json.loads((EVAL / "results_e2e.json").read_text())["details"]),
        ("PRO", archived("pro_qa")["details"]),
        ("MT", [r for s in archived("pro_multiturn")["sessions"] for r in s["turns"]]),
    ]:
        for r in group:
            key = r["id"] if suite != "MT" else f"{r['session_case_id']}:{r['turn']}"
            events = [[e["tool"], e["state"], e["t_ms"]] for e in r["tool_events"]]
            assert len(events) == r["tool_calls"]
            yield dict(
                suite=suite,
                id=key,
                category=r["category"],
                protocol_ok=not r["protocol_failed"],
                status=r["status"],
                ttft=r["ttft_ms"],
                total=r["total_ms"],
                events=events,
                tools=[e[0] for e in events],
                answer_chars=len(r["answer"]) if "answer" in r else None,
            )
    for row in archived("live_ab_20261216"):
        for arm in ["old", "new", "old-retry", "new-retry"]:
            if r := row.get(arm):
                yield dict(
                    suite="AB",
                    id=row["id"],
                    category=arm,
                    core=r["core_pass"],
                    status=r["status"],
                    ttft=r["delta_ms"],
                    total=r["ms"],
                    models=r["calls"],
                    tools=r["tools"],
                )


def stats(values):
    x = sorted(v for v in values if v is not None)

    def q(p):
        index = (len(x) - 1) * p
        i = int(index)
        return (
            round(x[i] + (index - i) * (x[min(len(x) - 1, i + 1)] - x[i]), 3)
            if x
            else None
        )

    return [len(x), q(0.5), q(0.90), q(0.95), q(1)]


def tail(r):
    return r["total"] - max(e[2] for e in r["events"]) if r.get("events") else None


def history(rows):
    tools = [r["tools"] for r in rows]
    with_tool = [r for r in rows if tail(r) is not None]
    return dict(
        total=stats(r["total"] for r in rows),
        ttft=stats(r["ttft"] for r in rows),
        status=dict(Counter(r["status"] for r in rows)),
        ok=sum(r["protocol_ok"] for r in rows)
        if rows and "protocol_ok" in rows[0]
        else None,
        core=sum(r["core"] for r in rows) if rows and "core" in rows[0] else None,
        models=stats(r.get("models") for r in rows),
        tools=stats(len(t) for t in tools),
        tool_count=sum(map(len, tools)),
        repeated_name_turns=sum(len(t) > len(set(t)) for t in tools),
        delta_before_last_tool=sum(
            r["ttft"] is not None and r["ttft"] < max(e[2] for e in r["events"])
            for r in with_tool
        ),
        tail=stats(tail(r) for r in with_tool),
        tail_share=round(
            sum(map(tail, with_tool)) / sum(r["total"] for r in with_tool), 4
        )
        if with_tool
        else None,
    )


def historical(rows):
    out = {}
    for suite in ["FO", "PRO", "MT", "AB"]:
        data = [r for r in rows if r["suite"] == suite]
        groups = {
            k: [r for r in data if r["category"] == k]
            for k in sorted({r["category"] for r in data})
        }
        if suite != "AB":
            groups.update(all=data, slow=[r for r in data if r["total"] > 5000])
            for t in [0, 1, 2, 3]:
                groups[f"tools_{t}"] = [r for r in data if min(len(r["tools"]), 3) == t]
        else:
            for n in [2, 3]:
                groups[f"new_calls_{n}"] = [
                    r for r in groups["new"] if r["models"] == n
                ]
        if suite == "FO":
            groups["version_diff"] = [
                r for r in data if r["id"] in ["FO-TV-02", "FO-TV-06"]
            ]
            groups["basic_version"] = [
                r
                for r in data
                if r["category"] == "temporal_version"
                and r not in groups["version_diff"]
            ]
        if suite == "PRO":
            for k, ids in [
                ("deadline", [17, 20, 36, 75, 80]),
                ("calc", [18, 37, 73, 74, 76, 77, 78, 79]),
                ("conditional", [19, 30, 31, 32, 45, 46, *range(59, 69)]),
            ]:
                groups[k] = [r for r in data if int(r["id"][-2:]) in ids]
            ok = [r for r in data if r["protocol_ok"]]
            for k, bucket in [
                ("short", [r for r in ok if r["answer_chars"] < 500]),
                ("long", [r for r in ok if r["answer_chars"] >= 1000]),
            ]:
                groups[k] = bucket
        if suite == "MT":
            groups["follow"] = [r for r in data if not r["id"].endswith(":1")]
            groups["first"] = [r for r in data if r["id"].endswith(":1")]
        out[suite] = {k: history(v) for k, v in groups.items()}
    return out


def summarize_lab(rows):
    out = {}
    for case in ["min", "long"]:
        chosen = [r for r in rows if r["case"] == case]
        baseline = {r["rep"]: r for r in chosen if r["arm"] == "A"}
        for arm in sorted({r["arm"] for r in chosen}):
            paired = [r for r in chosen if r["arm"] == arm and r["rep"]]
            assert len(paired) == 12 and len(baseline) == 13
            fields = [
                "total",
                "asgi",
                "delta",
                "paragraph",
                "useful_proxy",
                "verified",
                "finish",
                "contract_chars",
                "draft_chars",
                "tool_chars",
                "sql",
                "checkpoint_bytes",
                "bytes",
            ]
            metrics = {k: stats(r[k] for r in paired) for k in fields}
            for k in ["total", "paragraph"]:
                differences = [r[k] - baseline[r["rep"]][k] for r in paired]
                metrics["diff_" + k] = stats(differences)
                metrics["faster_" + k] = sum(d < 0 for d in differences)
            for key in [
                "session_ready",
                "agent_start",
                "first_checkpoint",
                "persist_start",
            ]:
                metrics[key] = stats(r["api"][key] for r in paired)
            metrics.update(
                tool_ms=stats(sum(r["tools"]) for r in paired),
                cp_ms=stats(sum(r["cp"]) for r in paired),
                session=stats(
                    r["api"]["session_ready"] - r["api"]["session_start"]
                    for r in paired
                ),
                review=stats(
                    r["api"]["review_end"] - r["api"]["review_start"]
                    for r in paired
                    if "review_end" in r["api"]
                ),
                startup=stats(
                    r["api"]["dsh_request"] - r["api"]["agent_start"]
                    for r in paired
                    if "dsh_request" in r["api"]
                ),
                done=stats(r["sse"][-1][1] for r in paired),
                frames=stats(len(r["sse"]) for r in paired),
                rep0=next(
                    r["total"] for r in chosen if r["arm"] == arm and not r["rep"]
                ),
                ok=sum(
                    r["terminal"] == "completed" and r["status"] == "answered"
                    for r in paired
                ),
            )
            out[case + "_" + arm] = metrics
    return out


def pilot():
    """Fixed first 28 logged direct requests, including tool-only nonanswers."""
    ledger = [r for r in read(DOC / "requests.jsonl") if r["n"] <= 28]
    assert Counter(r["event"] for r in ledger) == {"reserve": 28, "finish": 28}
    meta = {r["n"]: r for r in ledger if r["event"] == "reserve"}
    data = []
    for r in ledger:
        if r["event"] != "finish":
            continue
        item = meta[r["n"]]
        v = r["result"]
        # Only the manually inspected MIN fixture. Exact contiguous triple,
        # comparator, unit, edition and fixed alias; not a general claim check.
        prefix_ms = None
        if item["question"] == "MIN":
            required = "核心一级资本充足率不得低于5%，一级资本充足率不得低于6%，资本充足率不得低于8%[[e0000000000000001]]"
            for size, when in v["events"]:
                prefix = "".join(v["text"][:size].split())
                if (
                    required in prefix
                    and "《商业银行资本管理办法》（2023年发布" in prefix
                    and "第二十六条" in prefix
                ):
                    prefix_ms = when
                    break
        data.append(
            dict(
                prefix_min=prefix_ms,
                n=r["n"],
                arm=item["arm"],
                question=item["question"],
                state=v["state"],
                reason=v["finish_reason"],
                headers=v["headers_ms"],
                content=v["first_content_ms"],
                total=v["total_ms"],
                remaining=v["total_ms"] - v["first_content_ms"]
                if v["first_content_ms"] is not None
                else None,
                **v["usage"],
            )
        )

    def summary(g):
        return {
            k: stats(r[k] for r in g)
            for k in [
                "headers",
                "prefix_min",
                "content",
                "total",
                "remaining",
                "prompt_tokens",
                "completion_tokens",
            ]
        } | {
            "reason": dict(Counter(r["reason"] for r in g)),
            **{
                k: sum(r[k] for r in g)
                for k in [
                    "prompt_cache_hit_tokens",
                    "prompt_cache_miss_tokens",
                    "total_tokens",
                ]
            },
        }

    return {
        k: summary([r for r in data if k in ("all", r["arm"], r["question"])])
        for k in ["all", "A", "B", "C", "D", "MIN", "LEV", "SOL", "H08", "H10", "GAP"]
    }


def read(path):
    return list(map(json.loads, path.read_text(encoding="utf8").splitlines()))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--extract", action="store_true")
    p.add_argument("--lab", type=Path, default=DOC / "perf-lab.jsonl")
    args = p.parse_args()
    if args.extract:
        for row in project():
            print(json.dumps(row, ensure_ascii=False, separators=(",", ":")))
        return
    rows = read(DOC / "perf-history.jsonl")
    assert Counter(r["suite"] for r in rows) == dict(FO=60, PRO=90, MT=42, AB=57)
    result = dict(
        quantiles=["observed_n", "p50", "p90", "p95", "max"],
        history=historical(rows),
        lab=summarize_lab(read(args.lab)),
        pilot=pilot(),
    )
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))


if __name__ == "__main__":
    main()
