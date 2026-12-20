"""From backend: python -m eval.replay_search [--baseline-only] [--details].

Score only: no search(), stores, cache, providers, chat data or API calls.
One example = one query / candidate pair. Keep archive and stress separate.
"""

import argparse
import hashlib
import json
import re
from collections import Counter
from datetime import date
from itertools import groupby, pairwise, product
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from app.rag.parsing.text_utils import chinese_number
from app.schemas.search import SearchResponse, SearchResult
from eval import legacy_search_confidence as legacy

HERE = Path(__file__).resolve().parent
DOCS = HERE.parents[1] / "data" / "regulations"


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


def provisions(versions):
    # Read only the local, public document snapshots. Do not resolve source URLs.
    manifest = {row["id"]: row for row in read_json(DOCS / "manifest.json")}
    for code, (split, start, end) in versions.items():
        entry = manifest[code]
        text = (DOCS / entry["file"]).read_text(encoding="utf-8")
        if hashlib.sha256(text.encode()).hexdigest() != entry["sha256"]:
            raise ValueError(f"{code} snapshot changed; review labels first")
        title, note = entry["title"].rsplit("（", 1)
        status = "repealed" if end else "effective" if start else "unknown"
        version = dict(
            id=uuid5(NAMESPACE_URL, entry["title"]),
            version_note=note.rstrip("）"),
            effective_date=start,
            expiry_date=end,
            validity_status=status,
            published_date=None,
            document_number=None,
            source_url=None,
        )
        document = dict(id=uuid5(NAMESPACE_URL, title), title=title, issuer=None)
        # The first occurrence belongs to the act, not a later annex.
        articles = re.split(r"(?m)^(第[一二三四五六七八九十百零]+条)\s+", text)
        for n, (name, body) in enumerate(zip(articles[1::2], articles[2::2]), 1):
            body = re.split(r"(?m)^#", body, maxsplit=1)[0].strip()
            yield (
                (code, n),
                dict(document=document, version=version, article=name, content=body),
            )


def synthetic_signal(profile, position):
    # Profile and positions are frozen independently of the labels. No score
    # or rank in this function is inferred from the historical final sort key.
    dense, keyword, rerank, domain = profile
    rank = position + 1
    rrf = (1 + int(dense is not None)) / (60 + rank)
    return dict(
        dense_rank=rank if dense else None,
        dense_score=dense[position] if dense else None,
        keyword_rank=rank,
        keyword_score=keyword[position],
        rerank_rank=rank if rerank else None,
        rerank_score=rerank[position] if rerank else None,
        rerank_score_domain=domain,
        score=rerank[position] if rerank else rrf,
    ), rrf


def read_recording():
    """Optional local audit trace. Do not read any chat/session exports."""
    spec = read_json(HERE / "search_recorded_labels.json")
    path = HERE.parents[1] / "audit_admin/repair/search/expanded.json"
    raw = path.read_text(encoding="utf-8")
    if hashlib.sha256(raw.encode()).hexdigest() != spec["source_sha256_lf"]:
        raise ValueError("Recorded inputs differ; review before use")
    return spec, json.loads(raw)


def recorded_pairs():
    spec, data = read_recording()
    snapshots = [row for row in data if row["k"] == spec["k"]]
    for annotation, snapshot in zip(spec["dev"], snapshots, strict=True):
        qid, targets, labels, scope, rationale = annotation
        code = None
        for pos, (label, item) in enumerate(
            zip(labels.split(), snapshot["results"], strict=True)
        ):
            if ":" in label:
                code, label = label.split(":")
            m = re.fullmatch(r"(\d+)([DBN])(-?)", label)
            if not m or chinese_number(item["article"][1:-1]) != int(m[1]):
                raise ValueError(f"{qid}/{pos}: recorded provision changed")
            hit = SearchResult.model_validate(item)
            # Keep selectors for matching and version dedup; redact database IDs,
            # URLs and original metadata not used by the two scoring functions.
            hit.document.id = uuid5(NAMESPACE_URL, hit.document.title)
            hit.version.id = uuid5(NAMESPACE_URL, str(hit.version.id))
            hit.version.source_url = None
            hit.confidence = None
            rrf = None
            if hit.retrieval_source == "primary":
                rrf = sum(1 / (60 + r) for r in (hit.dense_rank, hit.keyword_rank) if r)
                if abs(rrf * 1.03 - hit.score) > 1e-9:
                    raise ValueError(f"{qid}/{pos}: unexpected primary sort score")
            yield dict(
                source="recorded",
                split="dev",
                qid=qid,
                query=snapshot["query"],
                as_of=spec["as_of"],
                mode="current",
                targets=targets,
                candidate=code,
                position=pos + 1,
                support=m[2],
                applicable=m[3] or "+",
                scope=scope,
                rationale=rationale,
                pipeline="graph-hybrid",
                cache="off",
                rrf=rrf,
                hit=hit.model_dump(mode="json"),
            )


def load_pairs():
    spec = read_json(HERE / "search_pairs.json")
    texts = dict(provisions(spec["versions"]))
    archive = read_json(HERE / "results_retrieval.json")
    history = {
        item["id"]: item["top_chunks"]
        for item in archive["pipelines"]["structured-hybrid"]["details"]
    }
    questions = {
        row["id"]: row["query"]
        for row in map(
            json.loads,
            (HERE / "finoracle_bench.jsonl").read_text(encoding="utf-8").splitlines(),
        )
    }
    rows = []
    for source in ("archive", "stress"):
        for qid, targets, labels, scope, note, *options in spec[source]:
            split = spec["versions"][targets.split()[0]][0]
            archived = source == "archive"
            query = questions[qid] if archived else options[1]
            day = options[2] if len(options) > 2 else spec["as_of"]
            mode = "historical" if day < spec["as_of"] else "current"
            code = None
            for pos, label in enumerate(labels.split()):
                if ":" in label:
                    code, label = label.split(":")
                m = re.fullmatch(r"(\d+)([DBN])([?-]?)", label)
                if not m or not code or spec["versions"][code][0] != split:
                    raise ValueError(f"{qid}: invalid label or leakage: {code} {label}")
                n = int(m[1])
                provision = texts[code, n]
                if archived:
                    chunk = history[qid][pos]
                    if (
                        chunk["article"] != provision["article"]
                        or chunk["document"] != provision["document"]["title"]
                    ):
                        raise ValueError(f"{qid}/{pos}: archived candidate changed")
                    rrf = None
                    signal = dict(
                        chunk_id=chunk["chunk_id"],
                        score=chunk["score"],
                        graph_rank=chunk["graph_rank"],
                        rerank_rank=chunk["rerank_rank"],
                        dense_rank=None,
                        dense_score=None,
                        keyword_rank=None,
                        keyword_score=None,
                    )
                else:
                    signal, rrf = synthetic_signal(spec["signals"][options[0]], pos)
                    signal["chunk_id"] = 10000 + len(rows)
                hit = SearchResult(
                    **provision,
                    **signal,
                    chapter="",
                    section="",
                    heading="",
                    ordinal=n,
                    page_start=None,
                    page_end=None,
                )
                rows.append(
                    dict(
                        source=source,
                        split=split,
                        qid=qid,
                        query=query,
                        as_of=day,
                        mode=mode,
                        targets=targets,
                        candidate=code,
                        position=pos + 1,
                        support=m[2],
                        applicable=m[3] or "+",
                        scope=scope,
                        rationale=note,
                        pipeline="structured-hybrid" if archived else options[0],
                        cache=archive["config"]["cold_cache_mode"]
                        if archived
                        else "off",
                        rrf=rrf,
                        hit=hit.model_dump(mode="json"),
                    )
                )
    if (
        digest(rows)
        != "b237339bc17c28dd5a74e8f7c39787d6e136f4047922790da66d8d3fb67cda58"
    ):
        raise ValueError("Replay inputs changed. Review frozen cases before reuse.")
    return rows


def score(row, method):
    hit = SearchResult.model_validate(row["hit"])
    day = date.fromisoformat(row["as_of"])
    if method == "A":
        return legacy.compute_hit_confidence(hit, as_of=day)
    from app.services.search import compute_hit_confidence

    return compute_hit_confidence(
        hit,
        as_of=day,
        query=row["query"],
        temporal_mode=row["mode"],
        explicit_date=row["mode"] == "historical",
    )


def depth_check(method):
    """Only compare the same query/chunk across actual recorded depths."""
    spec, data = read_recording()
    reference = {}
    counts = {12: Counter(), 20: Counter()}
    old_diffs = 0
    for snapshot in data:
        depth = snapshot["k"]
        for hit in snapshot["results"]:
            row = dict(
                query=snapshot["query"], hit=hit, mode="current", as_of=spec["as_of"]
            )
            key = (row["query"], hit["chunk_id"])
            value = score(row, method).score
            if depth == spec["k"]:
                reference[key] = value
                old_diffs += int(method == "A" and hit["confidence"]["score"] != value)
            elif key in reference:
                counts[depth]["common"] += 1
                counts[depth]["changed"] += int(value != reference[key])
    if method == "A":
        print("A 7-depth differences vs recorded", old_diffs, "/", len(reference))
    print(method, "recorded_depth", json.dumps(counts))


def metrics(rows, scores):
    bins = [Counter() for _ in range(3)]
    pairs = [0, 0, 0]
    reversals = adjacent = 0
    grouped = {}
    unique_direct = {}
    for row, value in zip(rows, scores, strict=True):
        key = row["support"] + row["applicable"]
        bins[(value >= 55) + (value >= 80)][key] += 1
        grouped.setdefault(row["qid"], []).append((key, value))
        if key == "D+":
            identity = row["qid"], row["candidate"], row["hit"]["article"]
            unique_direct[identity] = max(value, unique_direct.get(identity, 0))
    for results in grouped.values():
        for (x, vx), (y, vy) in product(results, repeat=2):
            if x == "D+" and y not in ("D+", "D?"):
                pairs[(vx > vy) - (vx < vy) + 1] += 1
        for (_, prev), (_, nxt) in pairwise(results):
            adjacent += 1
            reversals += nxt > prev
    return dict(
        bins=bins,
        wrong_high=bins[2].total() - bins[2]["D+"] - bins[2]["D?"],
        high_support=[bins[2]["D+"], sum(b["D+"] for b in bins)],
        high_support_distinct=[
            sum(v >= 80 for v in unique_direct.values()),
            len(unique_direct),
        ],
        loss_tie_win=pairs,
        display_rises=[reversals, adjacent],
    )


def scopes(rows, method):
    """Replay whole-result summaries, including legacy populated responses."""
    out = {}
    for qid, group in groupby(rows, key=lambda r: r["qid"]):
        batch = list(group)
        first = batch[0]
        hits = [SearchResult.model_validate(r["hit"]) for r in batch]
        for hit, row in zip(hits, batch, strict=True):
            hit.confidence = score(row, "A")
        overall = legacy.compute_search_confidence(hits)
        if method == "A":
            out[qid] = overall.model_dump()
            continue
        from app.services.search_match import attach_confidence

        day = date.fromisoformat(first["as_of"])
        response = SearchResponse(
            query=first["query"],
            pipeline=first["pipeline"],
            results=hits,
            confidence=overall,
        )
        # Test legacy populated fields, serialization and reducing top_k on
        # fixed inputs, not a real cache or re-running retrieval at a new k.
        for k in (len(hits), 1):
            response.results = hits[:k]
            enriched = attach_confidence(
                SearchResponse.model_validate_json(response.model_dump_json()),
                as_of=day,
                temporal_mode=first["mode"],
                explicit_date=first["mode"] == "historical",
            )
            if enriched.confidence is not None or not enriched.coverage:
                raise ValueError(f"{qid}: obsolete global score or missing scope")
            for item, row in zip(enriched.results, batch[:k], strict=True):
                if item.chunk_id != row["hit"]["chunk_id"] or item.confidence != score(
                    row, method
                ):
                    raise ValueError(f"{qid}: unstable order or display")
            if k > 1:
                out[qid] = enriched.coverage.model_dump(mode="json")
                # Offline alternative only: mean of the first three distinct
                # provisions in original order, not an adequacy estimate.
                distinct = {}
                for item in enriched.results:
                    key = (item.version.id, item.article)
                    distinct.setdefault(key, item.confidence.score)
                top = list(distinct.values())[:3]
                out[qid]["distinct_mean"] = round(sum(top) / len(top))
    return out


def run(rows, method):
    results = [score(row, method).model_dump() for row in rows]
    scores = [item["score"] for item in results]
    reverse = [score(r, method).model_dump() for r in reversed(rows)]
    print(method, "score digest", digest(results), "stable", results == reverse[::-1])
    for source, split in sorted({(r["source"], r["split"]) for r in rows}):
        indices = [
            i
            for i, row in enumerate(rows)
            if row["source"] == source and row["split"] == split
        ]
        m = metrics([rows[i] for i in indices], [scores[i] for i in indices])
        print(method, source, split, json.dumps(m, sort_keys=True))
    if any(row["source"] == "recorded" for row in rows):
        depth_check(method)
    return results, scopes(rows, method)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--details", action="store_true")
    parser.add_argument("--baseline-only", action="store_true")
    parser.add_argument(
        "--recorded",
        action="store_true",
        help="also use local, ignored graph retrieval snapshot",
    )
    args = parser.parse_args()
    rows = load_pairs()
    if args.recorded:
        rows.extend(recorded_pairs())
    print("input", len(rows), digest(rows))
    results = {"A": run(rows, "A")}
    if not args.baseline_only:
        results["B"] = run(rows, "B")
    scope_counts = Counter()
    for qid, group in groupby(rows, key=lambda r: r["qid"]):
        batch = list(group)
        summary = {k: v[1][qid] for k, v in results.items()}
        covered = batch[0]["scope"] == "full"
        scope_counts["full" if covered else "missing"] += 1
        if summary["A"]["score"] >= 80:
            scope_counts["A_high_full" if covered else "A_high_missing"] += 1
        if "B" in summary and summary["B"]["distinct_mean"] >= 80:
            scope_counts["mean_high_full" if covered else "mean_high_missing"] += 1
        if not args.details:
            summary["A"] = summary["A"]["score"]
            if "B" in summary:
                summary["mean"] = summary["B"]["distinct_mean"]
                summary["B"] = summary["B"]["gaps"]
        print(qid, batch[0]["scope"], json.dumps(summary, ensure_ascii=False))
    print("summary diagnostics", json.dumps(scope_counts, sort_keys=True))
    if args.details:
        for i, row in enumerate(rows):
            print(
                json.dumps(
                    {**row, **{k: v[0][i] for k, v in results.items()}},
                    ensure_ascii=False,
                )
            )


if __name__ == "__main__":
    main()
