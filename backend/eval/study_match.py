"""Frozen scoring replay. From backend: python -B -m eval.study_match [summary|raw|timing|panel]."""

import argparse
import json
import math
import platform
from collections import Counter, defaultdict
from dataclasses import asdict
from itertools import pairwise, product
from statistics import median
from time import perf_counter_ns

from app.schemas.search import SearchConfidence, SearchResponse
from eval import study_match_inputs as data
from eval import study_match_rules as rules

ARMS = "ABCD"


def groups(rows, key):
    out = defaultdict(list)
    for row in rows:
        out[key(row)].append(row)
    return out


def by_query(rows):
    return groups(rows, lambda r: r["qid"])


def article_key(row):
    h = row["hit"]
    return (
        row["qid"],
        h.version.id,
        rules.prod._identity(h)[1] or h.content or h.chunk_id,
    )


def fit(rows):
    observations = []
    for row in rows:
        if row["group"] == "archive/dev" and row["label"][1] != "U":
            f = rules.features(row["q"], row["hit"])
            observations.append((row["qid"], rules.bucket(f), row["label"] == "DA"))
    mapping = rules.fit_ordinal([(x, y) for _, x, y in observations])
    loo = {
        qid: rules.fit_ordinal([(x, y) for k, x, y in observations if k != qid])
        for qid in sorted({k for k, _, _ in observations})
    }
    return dict(
        mapping=mapping,
        training=[
            dict(
                positive=sum(y for _, x, y in observations if x == b),
                n=sum(x == b for _, x, _ in observations),
            )
            for b in range(3)
        ],
        omit_one_query=loo,
    )


def levels(v):
    d = v["D"]["action"]
    return {
        **{arm: v[arm]["level"] for arm in "ABC"},
        "D": "high"
        if d.startswith("优先")
        else "low"
        if d.startswith("弱")
        else "medium",
    }


def without_routes(hit):
    # Stress ablation only. Never reverse the final score into missing raw features.
    return hit.model_copy(
        update={
            k: None
            for k in [
                "retrieval_source",
                "relation_type",
                "seed_chunk_id",
                *[
                    f"{p}_{s}"
                    for p in ("dense", "keyword", "graph", "visual", "rerank")
                    for s in ("rank", "score")
                ],
            ]
        }
    )


def attach(rows, hits):
    first = rows[0]
    q = first["q"]
    stale = SearchConfidence(score=100, level="high", reasons=["旧缓存"])
    old = SearchResponse(
        query=q.text,
        pipeline=first["pipeline"],
        results=[h.model_copy(update={"confidence": stale}) for h in hits],
        confidence=stale,
    )
    if all(h.score is not None for h in hits):
        old = SearchResponse.model_validate_json(old.model_dump_json())
    return rules.prod.attach_confidence(
        old, as_of=q.day, temporal_mode=q.mode, explicit_date=q.explicit
    )


def replay(rows, mapping):
    out = []
    for batch in by_query(rows).values():
        hits = [x["hit"] for x in batch]
        response = attach(batch, hits)
        if response.confidence is not None or response.coverage is None:
            raise ValueError("obsolete global score")
        if (
            attach(batch, hits[:1]).results != response.results[:1]
            or attach(batch, hits[::-1]).results[::-1] != response.results
        ):
            raise ValueError("production changes with order or prefix")
        for row, enriched in zip(batch, response.results, strict=True):
            q, h = row["q"], row["hit"]
            v = rules.assess(q, h, mapping)
            if (
                enriched.chunk_id != h.chunk_id
                or enriched.confidence.model_dump() != v["A"]
                or rules.assess(q, enriched, mapping) != v
            ):
                raise ValueError("stale payload changed scoring or order")
            if rules.assess(q, h.model_copy(update={"score": -9999.0}), mapping) != v:
                raise ValueError("sort key leaked into scoring")
            removed = rules.assess(q, without_routes(h), mapping)
            out.append(
                {
                    **row,
                    "output": v,
                    "bands": levels(v),
                    "no_routes": levels(removed),
                    "temporal_note": enriched.temporal_note,
                    "coverage": response.coverage.model_dump(mode="json"),
                }
            )
    for x in reversed(out):
        if rules.assess(x["q"], x["hit"], mapping) != x["output"]:
            raise ValueError("unstable replay")
    return out


def raw(row):
    h = row["hit"]
    # Text is kept once in the frozen originals, addressed by qid, pos, ref, digest.
    return {
        **row,
        "q": asdict(row["q"]),
        "hit": h.model_dump(
            mode="json", exclude={"content", "confidence", "temporal_note"}
        ),
        "text_sha256": data.sha(h.content.encode()),
    }


def pair_counts(rows, arm, *, applicable=False, numeric=False):
    result = [0, 0, 0]

    def score(r):
        return (
            r["output"]["A"]["score"] if numeric else rules.BANDS.index(r["bands"][arm])
        )

    for batch in by_query(rows).values():
        for x, y in product(batch, repeat=2):
            if (x["label"] == "DA" if applicable else x["label"][0] == "D") and y[
                "label"
            ][0] == "B":
                diff = score(x) - score(y)
                result[0 if diff > 0 else 1 if diff == 0 else 2] += 1
    return result


def metrics(rows, arm):
    hist = {
        b: Counter(r["label"] for r in rows if r["bands"][arm] == b)
        for b in rules.BANDS
    }
    total = sum(hist.values(), Counter())
    low, _, high = hist.values()
    n = high.total()
    errors = n - high["DA"] - high["DU"]

    def axis(c, i, v):
        return sum(z for k, z in c.items() if k[i] == v)

    return dict(
        n=len(rows),
        bins=hist,
        high_direct=[axis(high, 0, "D"), n],
        high_applicable=[axis(high, 1, "A"), n],
        high_DA=[high["DA"], n],
        high_X=[axis(high, 1, "X"), axis(total, 1, "X")],
        wrong_in_high=[errors, n],
        wrong_in_neg=[errors, len(rows) - total["DA"] - total["DU"]],
        worst_in_high=[errors + high["DU"], n],
        DA_coverage=[high["DA"], total["DA"]],
        DA_low=[low["DA"], total["DA"]],
        low_DA=[low["DA"], low.total()],
        D_vs_B=pair_counts(rows, arm),
        DA_vs_B=pair_counts(rows, arm, applicable=True),
        **(
            {"points_D_vs_B": pair_counts(rows, arm, numeric=True)}
            if arm == "A"
            else {}
        ),
    )


def hit_stats(rows, arm):
    def high(x):
        return x["bands"][arm] == "high"

    def error(x):
        return high(x) and x["label"] not in ("DA", "DU")

    def ids(predicate):
        return [f"{x['qid']}.{x['pos']}" for x in rows if predicate(x)]

    query = by_query(rows)

    def queries(apply, condition):
        eligible = [v for v in query.values() if condition(v)]
        return [sum(any(apply(x) for x in v) for v in eligible), len(eligible)]

    keys = groups(rows, article_key)
    # Never join a high background fragment to a direct label elsewhere in its article.
    direct_keys = [v for v in keys.values() if any(x["label"] == "DA" for x in v)]
    dedup = [
        max(v, key=lambda r: rules.BANDS.index(r["bands"][arm])) for v in keys.values()
    ]
    pairs = list(pair for v in query.values() for pair in pairwise(v))
    return dict(
        chunk=metrics(rows, arm),
        representative=metrics(dedup, arm),
        distinct_DA_coverage=[
            sum(any(high(x) and x["label"] == "DA" for x in v) for v in direct_keys),
            len(direct_keys),
        ],
        distinct_wrong_any=sum(any(error(x) for x in v) for v in keys.values()),
        queries_with_wrong=queries(error, lambda _: True),
        queries_with_high_DA=queries(
            lambda x: high(x) and x["label"] == "DA",
            lambda v: any(x["label"] == "DA" for x in v),
        ),
        none_with_high=queries(
            high,
            lambda v: (
                v[0]["scope"] == "None" and not any(r["label"] == "DU" for r in v)
            ),
        ),
        partial_with_high=queries(high, lambda v: v[0]["scope"] == "Partial"),
        adjacent_rises=[
            sum(
                rules.BANDS.index(b["bands"][arm]) > rules.BANDS.index(a["bands"][arm])
                for a, b in pairs
            ),
            len(pairs),
        ],
        wrong_high=ids(error),
        unknown_direct_high=ids(lambda r: high(r) and r["label"] == "DU"),
        low_direct=ids(lambda r: r["label"] == "DA" and r["bands"][arm] == "low"),
        lost_high_DA=ids(
            lambda r: r["label"] == "DA" and not high(r) and r["bands"]["A"] == "high"
        ),
        gained_high_DA=ids(
            lambda r: r["label"] == "DA" and high(r) and r["bands"]["A"] != "high"
        ),
        removing_routes_changed=ids(lambda x: x["bands"][arm] != x["no_routes"][arm]),
    )


def summarize(rows):
    query = by_query(rows)
    gaps = Counter(
        ("full" if v[0]["scope"] == "Full" else "missing")
        + ("_advisory" if v[0]["coverage"]["gaps"] else "_silent")
        for v in query.values()
    )
    mixed = [
        k[0]
        for k, v in groups(rows, article_key).items()
        if len({x["label"] for x in v}) > 1
    ]
    undated = [
        x
        for x in rows
        if x["hit"].version.effective_date is None
        or x["hit"].version.validity_status == "unknown"
    ]
    hi_undated = [x for x in undated if x["bands"]["A"] == "high"]
    return dict(
        queries=len(query),
        scopes=Counter(v[0]["scope"] for v in query.values()),
        advisory=gaps,
        mixed_article=mixed,
        undated=dict(
            n=len(undated),
            warned_A=sum(x["temporal_note"] != "登记有效" for x in undated),
            warned_D=sum(
                x["output"]["D"]["date"] != "基准日在登记期间内" for x in undated
            ),
            high_A=len(hi_undated),
        ),
        high_without_route=Counter(
            r["label"]
            for r in rows
            if r["bands"]["A"] == "high" and not r["output"]["features"]["strength"]
        ),
        **{a: hit_stats(rows, a) for a in ARMS},
    )


def summary(scored, train):
    subsets = groups(scored, lambda x: x["group"].split("/")[0])
    subsets.update(
        {k: v for k, v in groups(scored, lambda x: x["group"]).items() if "/" in k}
    )
    # Sensitivity: prefer unreranked observation when multiple pipes share exact query/fragment.
    unique = groups(
        subsets["pro"],
        lambda r: (r["q"], r["hit"].version.id, r["hit"].article, r["hit"].content),
    )
    subsets["pro/once"] = [v[0] for v in unique.values()]
    # Sensitivity only: remove whole questions flagged before inspecting candidate scores.
    disputed = {
        s["id"]
        for s in data.read_lines("study_blind.jsonl", data.BLIND_SHA)
        if s.get("review")
    }
    subsets["blind/undisputed"] = [
        x for x in subsets["blind"] if x["qid"] not in disputed
    ]
    return {
        "frozen": {k: v for k, v in vars(data).items() if k.endswith("_SHA")},
        "fit": train,
        "passed_checks": dict(
            reversed=len(scored),
            sort_perturbed=len(scored),
            stale_order_prefix_queries=len(by_query(scored)),
            serialized_hits=sum(r["hit"].score is not None for r in scored),
        ),
        "sets": {k: summarize(v) for k, v in subsets.items()},
    }


def timing(rows, mapping):
    # Measure complete independent hit paths, including feature computation for each.
    def d(q, h):
        a = rules.baseline(q, h)
        f = rules.features(q, h)
        return rules.dimensions(a, rules.rule(f), f)

    methods = [
        rules.baseline,
        lambda q, h: rules.rule(rules.features(q, h)),
        lambda q, h: rules.ordinal(rules.features(q, h), mapping),
        d,
    ]
    arrays = defaultdict(list)
    for j in range(-1, 20):
        for k, row in enumerate(rows):
            for t in range(4):
                idx = (k + t + j) % 4
                func = methods[idx]
                before = perf_counter_ns()
                result = func(row["q"], row["hit"])
                ns = perf_counter_ns() - before
                if j >= 0 and result:
                    arrays[ARMS[idx]].append(ns)

    def quantiles(xs):
        return dict(
            n=len(xs),
            p50_us=median(xs) / 1000,
            p95_us=sorted(xs)[math.ceil(len(xs) * 0.95) - 1] / 1000,
            pass_us=[
                round(sum(xs[i : i + len(rows)]) / 1000, 2)
                for i in range(0, len(xs), len(rows))
            ],
        )

    return dict(
        platform=platform.platform(),
        python=platform.python_version(),
        warmup=1,
        passes=20,
        hits_per_pass=len(rows),
        by_method={k: quantiles(arrays[k]) for k in ARMS},
        paired_delta_vs_A={
            k: quantiles([x - y for x, y in zip(arrays[k], arrays["A"], strict=True)])
            for k in "BCD"
        },
    )


def panel(mapping):
    # Optional cross-study integration. Public local fixture only, no generation, no HTTP.
    from eval.study_panel import DAY, fixture, panel

    out = {}
    for name in panel():
        text, refs, _, _ = fixture(name)
        q = rules.Query(text, DAY)
        hits = [
            data.Unranked(
                **ref.model_dump(),
                ordinal=i,
                dense_score=None,
                dense_rank=None,
                keyword_rank=None,
                keyword_score=None,
            )
            for i, ref in enumerate(refs, 1)
        ]
        response = attach([dict(q=q, pipeline="public-fixture")], hits)
        out[name] = dict(
            query=text,
            coverage=response.coverage.model_dump(mode="json"),
            hits=[
                dict(
                    article=h.article,
                    chunk_id=h.chunk_id,
                    text_sha256=data.sha(h.content.encode()),
                    **rules.assess(q, h, mapping),
                )
                for h in hits
            ],
        )
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "mode",
        choices=("summary", "raw", "timing", "panel"),
        default="summary",
        nargs="?",
    )
    mode = parser.parse_args().mode
    rows = data.load()
    train = fit(rows)
    mapping = train["mapping"]
    if mode == "timing":
        result = timing(rows, mapping)
    elif mode == "panel":
        result = panel(mapping)
    else:
        scored = replay(rows, mapping)
        if mode == "raw":
            for r in scored:
                print(
                    json.dumps(
                        raw(r), ensure_ascii=False, default=str, separators=(",", ":")
                    )
                )
            return
        result = summary(scored, train)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
