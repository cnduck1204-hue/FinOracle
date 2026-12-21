"""Check the blind projection, frozen annotations and cited regulation excerpts offline."""

import json
import re
from collections import Counter
from hashlib import sha256
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parents[1] / "data" / "regulations"
BLIND = "fa9e5f1193a317689f3b2688bb26874a00a18eb85c8cb3c1151fd4c051b3f828"
FROZEN = "d5d04399cf80ec3969e6b7ad198b09d1b80d5f080dd7a3259add9080f1455ffa"
QUERY = ("id", "question", "as_of", "mode")
HIT = ("key", "document", "article", "snippet", "validity_status", "effective_date")


def blind_view(row):
    item = {field: row[field] for field in QUERY}
    item["candidates"] = sorted(
        ({field: hit[field] for field in HIT} for hit in row["candidates"]),
        key=lambda c: c["key"],
    )
    return item


def verify():
    if not __debug__:
        raise RuntimeError("Run without -O so verification checks are enabled")
    with (HERE / "study_match_pro.jsonl").open(encoding="utf-8") as f:
        inputs = [blind_view(json.loads(line)) for line in f]
    raw = (HERE / "study_signal.jsonl").read_bytes()
    assert sha256(raw).hexdigest() == FROZEN, "annotation file changed"
    labels = [json.loads(line) for line in raw.splitlines()]
    by_id = {q["id"]: q for q in inputs}
    assert len(inputs) == len(by_id) == len(labels) == 11
    blind = "".join(
        json.dumps(by_id[q["id"]], ensure_ascii=False) + "\n" for q in labels
    )
    assert sha256(blind.encode()).hexdigest() == BLIND, "blind input changed"
    manifest = json.loads((SOURCE / "manifest.json").read_text(encoding="utf-8"))
    docs = {d["id"]: d for d in manifest}
    counts = Counter()
    seen = {}
    for q in labels:
        original = by_id[q["id"]]
        assert all(q[field] == original[field] for field in QUERY)
        for c, hit in zip(q["candidates"], original["candidates"], strict=True):
            assert all(
                c[field] == hit[field] for field in ("key", "article", "snippet")
            )
            d = docs[c["source"]]
            assert hit["document"] == d["file"].split("_")[1]
            text = (SOURCE / d["file"]).read_bytes()
            assert sha256(text).hexdigest() == d["sha256"], d["file"]
            lines = text.decode().splitlines()
            start, end = c["lines"]
            excerpt = " ".join(" ".join(lines[start - 1 : end]).split())
            assert c["snippet"] in excerpt, c["key"]
            # Table-only slices need the parent article, not just a numeric match.
            heading = next(
                line.split()[0]
                for line in reversed(lines[:start])
                if re.match(r"^第\S+条\s", line)
            )
            assert heading == c["article"], c["key"]
            pair = (*[q[f] for f in QUERY[1:]], c["source"], c["snippet"])
            label = c["support"] + c["applicability"]
            assert seen.setdefault(pair, label) == label, c["key"]
            counts[label] += 1
    assert counts.total() == 39 and len(seen) == 33
    print(f"{len(labels)} groups; {counts.total()} pairs; {len(seen)} unique; {counts}")


if __name__ == "__main__":
    verify()
