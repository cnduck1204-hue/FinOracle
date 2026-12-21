"""Read-only study adapters. From backend: python -m eval.study_match_inputs to re-extract Pro."""

import hashlib
import json
import subprocess
from datetime import date
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from app.schemas.search import SearchResult
from eval import replay_search as history
from eval import study_match_rules as rules

HERE = Path(__file__).resolve().parent
PRO = "e21d9dafb3e3826390cbfcbb7dd3bcf56b97a31d:backend/eval/results_pro_search.json"
PRO_SRC_SHA = "0ddc44c2ef20558a4f095f18013becedfc6655c6f610880d4adf940a2b8462d6"
RULE_SHA = "74091a338d95c06ed98e9db2f17ed74f96972f09e46e71b85d03a3fa49633cf1"
PROD_SHA = "67c2ce9ec4664eb71042acbf2db04cc8531b7d52416e8810015afc96605e554d"
BLIND_SHA = "d258188a53f50c1f0664ae86e94cc587b3ef98f7cb073f040044776b88af8520"
PRO_SHA = "f33c11c5a794295d1ae7f42a585514272b15985393a09112f0c5ed86c33faf52"
LABEL_SHA = "d5d04399cf80ec3969e6b7ad198b09d1b80d5f080dd7a3259add9080f1455ffa"


class Unranked(SearchResult):
    """No final sort key exists for the constructed blind set. Never passed to search()."""

    score: float | None = None


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def frozen(path, expected):
    raw = path.read_bytes().replace(b"\r\n", b"\n")
    if sha(raw) != expected:
        raise ValueError(
            f"{path.name} changed; review before reusing frozen comparisons"
        )
    return raw


def read_lines(name, expected):
    return [json.loads(line) for line in frozen(HERE / name, expected).splitlines()]


def extract_pro():
    raw = subprocess.check_output(["git", "show", PRO], cwd=HERE)
    if sha(raw) != PRO_SRC_SHA:
        raise ValueError("Pro snapshot mismatch")
    traces = json.loads(raw)["pipelines"]
    for tag, source, selected in [
        (
            "G",
            "graph-hybrid",
            {13: 8, 18: 4, 17: 3, 24: 3, 29: 3, 36: 3, 39: 3, 42: 3, 43: 3},
        ),
        ("R", "graph-hybrid-rerank", {13: 3, 43: 3}),
    ]:
        questions = {e["id"]: e for e in traces[source]["details"]}
        for i, k in selected.items():
            qid, origin = f"{tag}{i}", f"PRO-SR-{i}"
            row = questions[origin]
            candidates = []
            for j, h in enumerate(row["top_results"][:k], 1):
                if h["rank"] != j:
                    raise ValueError("Changed Pro order")
                # No old recommendations, confidence or expected relevance.
                candidates.append(
                    {
                        "key": sha(f"{qid}:{j}".encode())[:8],
                        **{
                            key: value
                            for key, value in h.items()
                            if key != "confidence"
                        },
                    }
                )
            yield dict(
                id=qid,
                origin=origin,
                pipeline=source,
                question=row["query"],
                as_of="2020-06-01" if i == 39 else "2026-12-14",
                mode="historical" if i == 39 else "all" if i == 18 else "current",
                explicit_date=i == 39,
                candidates=candidates,
            )


def make_hit(row, pos, *, pro):
    title = row["document"] if pro else row["title"]
    status = row["validity_status"] if pro else row["status"]
    version = f"{title}:{row['effective_date']}:{row.get('doc_id', '')}"
    paths = {
        key: row.get(key)
        for key in (
            "dense_rank",
            "dense_score",
            "keyword_rank",
            "keyword_score",
            "graph_rank",
            "rerank_rank",
            "rerank_score",
            "retrieval_source",
        )
    }
    cls = SearchResult if pro else Unranked
    return cls(
        chunk_id=row["chunk_id"]
        if pro
        else -pos,  # negative ID only inside the blind query
        score=row.get("score"),
        **paths,
        document=dict(id=uuid5(NAMESPACE_URL, title), title=title, issuer=None),
        version=dict(
            id=uuid5(NAMESPACE_URL, version),
            version_note=row.get("version_note"),
            validity_status=status,
            effective_date=row["effective_date"],
            expiry_date=row.get("expiry_date"),
            document_number=None,
            published_date=None,
            source_url=None,
        ),
        ordinal=pos,
        chapter="",
        section="",
        article=row["article"],
        heading="",
        content=row["snippet"] if pro else row["text"],
        page_start=None,
        page_end=None,
    )


def public():
    for (
        row
    ) in history.load_pairs():  # validates public snapshots & original 148-pair digest
        yield dict(
            group=f"{row['source']}/{row['split']}",
            qid=row["qid"],
            pos=row["position"],
            q=rules.Query(
                row["query"],
                date.fromisoformat(row["as_of"]),
                row["mode"],
                row["mode"] == "historical",
            ),
            hit=SearchResult.model_validate(row["hit"]),
            label=row["support"] + {"+": "A", "-": "X", "?": "U"}[row["applicable"]],
            scope=row["scope"].title(),
            pipeline=row["pipeline"],
            ref=row["candidate"],
            rrf=row["rrf"],
        )


def added(*, pro):
    labels = {}
    if pro:
        labels = {r["id"]: r for r in read_lines("study_signal.jsonl", LABEL_SHA)}
        samples = read_lines("study_match_pro.jsonl", PRO_SHA)
    else:
        samples = read_lines("study_blind.jsonl", BLIND_SHA)
    for s in samples:
        qid = s["id"]
        annotations = labels.pop(qid) if pro else s
        indexed = {x["key"]: x for x in annotations["candidates"]} if pro else {}
        q = rules.Query(
            s["question"], date.fromisoformat(s["as_of"]), s["mode"], s["explicit_date"]
        )
        for pos, row in enumerate(s["candidates"], 1):
            a = indexed.pop(row["key"]) if pro else row
            if pro and (
                any(s[k] != annotations[k] for k in ("question", "as_of", "mode"))
                or any(row[k] != a[k] for k in ("article", "snippet"))
            ):
                raise ValueError(f"Pro sample and blind text disagree: {qid}/{pos}")
            label = a["support"] + a["applicability"]
            if label not in {x + y for x in "DBN" for y in "AXU"} or annotations[
                "scope"
            ] not in ("Full", "Partial", "None"):
                raise ValueError(f"Unknown annotation: {qid}/{pos}")
            hit = make_hit(row, pos, pro=pro)
            yield dict(
                group=("pro/" + s["pipeline"] if pro else "blind"),
                qid=qid,
                pos=pos,
                q=q,
                hit=hit,
                label=label,
                scope=annotations["scope"],
                pipeline=s.get("pipeline", "unranked"),
                ref=row["key"] if pro else row["doc_id"],
                rrf=None,
            )
        if indexed:
            raise ValueError(f"Extra annotations in {qid}")
    if labels:
        raise ValueError("Unused Pro query labels")


def load():
    frozen(Path(rules.__file__), RULE_SHA)
    frozen(Path(rules.prod.__file__), PROD_SHA)
    return [*public(), *added(pro=True), *added(pro=False)]


if __name__ == "__main__":
    for item in extract_pro():
        print(json.dumps(item, ensure_ascii=False, separators=(",", ":")))
