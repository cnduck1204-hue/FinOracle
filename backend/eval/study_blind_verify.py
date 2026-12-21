"""Verify the frozen regulatory stress set. Local files and pdftotext only."""

import json
import re
import subprocess
from collections import Counter, defaultdict
from datetime import date
from hashlib import sha256
from pathlib import Path

HERE = Path(__file__).resolve().parent
DOCS = HERE.parents[1] / "data" / "regulations"
DIGEST = "d258188a53f50c1f0664ae86e94cc587b3ef98f7cb073f040044776b88af8520"


def question_key(text):
    return re.sub(r"[^\w]", "", text.casefold())


def verify():
    if not __debug__:
        raise RuntimeError("Run without -O to enable verification")
    manifest = {
        d["id"]: d
        for d in json.loads((DOCS / "manifest.json").read_text(encoding="utf-8"))
    }
    raw = (HERE / "study_blind.jsonl").read_bytes()
    assert sha256(raw).hexdigest() == DIGEST, (
        "Blind set changed; do not quote frozen results."
    )
    rows = [json.loads(line) for line in raw.splitlines()]
    assert len({r["id"] for r in rows}) == len(rows)
    public = set()
    for path in HERE.glob("*.jsonl"):
        if path.name.startswith("study_"):
            continue
        for line in path.read_bytes().splitlines():
            q = json.loads(line)
            public.add(question_key(q.get("query") or q["question"]))
    dev = set(
        json.loads((HERE / "search_pairs.json").read_text(encoding="utf-8"))["versions"]
    )
    dev.add("B05")  # also excluded: recorded bank supervision excerpts
    sources, support, scopes = {}, Counter(), Counter()
    unique = defaultdict(set)
    for row in rows:
        qid, day = row["id"], date.fromisoformat(row["as_of"])
        assert question_key(row["question"]) not in public, qid
        covered = set()
        for c in row["candidates"]:
            code = c["doc_id"]
            assert code not in dev, (qid, code)
            path = DOCS / manifest[code]["file"]
            assert str(path.relative_to(HERE.parents[1])) == c["source"]
            if code not in sources:
                assert (
                    sha256(path.read_bytes()).hexdigest() == manifest[code]["sha256"]
                ), path
                if path.suffix == ".pdf":
                    data = subprocess.check_output(
                        ["pdftotext", "-layout", str(path), "-"]
                    )
                    sources[code] = data.decode("utf-8").split("\f")
                else:
                    sources[code] = path.read_text(encoding="utf-8").splitlines()
            first, last = c["lines"]
            assert 1 <= first <= last <= len(sources[code])
            excerpt = "\n".join(sources[code][first - 1 : last])
            if path.suffix == ".pdf":
                assert c["unit"] == "page" and c["text"] in "".join(excerpt.split()), (
                    qid,
                    path,
                )
            else:
                assert c["unit"] == "line" and c["text"] == excerpt, (qid, path)
            assert c["fragment"] or c["text"].startswith(c["article"]), qid
            assert c["support"] in ("D", "B", "N") and c["applicability"] in (
                "A",
                "X",
                "U",
            )
            assert bool(c["targets"]) == (c["support"] == "D")
            assert all(1 <= t <= len(row["targets"]) for t in c["targets"])
            start, end = c["effective_date"], c["expiry_date"]
            if not start:
                assert c["status"] == "unknown" and c["applicability"] == "U"
            elif day < date.fromisoformat(start) or (
                end and day >= date.fromisoformat(end)
            ):
                assert c["applicability"] == "X"
            label = c["support"] + c["applicability"]
            if label == "DA":
                covered.update(c["targets"])
            support[label] += 1
            unique[qid, code, c["article"]].add(label)
        scope = (
            "Full"
            if len(covered) == len(row["targets"])
            else "Partial"
            if covered
            else "None"
        )
        assert scope == row["scope"] and bool(row["gap"]) == (scope != "Full"), qid
        scopes[scope] += 1
    return {
        "sha256": DIGEST,
        "queries": len(rows),
        "documents": sorted(sources),
        "public_comparison_unique": len(public),
        "pairs": sum(support.values()),
        "labels": dict(support),
        "scope": dict(scopes),
        "unique_articles_per_query_total": len(unique),
        "mixed_label_article_groups": [
            k for k, labels in unique.items() if len(labels) > 1
        ],
    }


if __name__ == "__main__":
    print(json.dumps(verify(), indent=2, ensure_ascii=False))
