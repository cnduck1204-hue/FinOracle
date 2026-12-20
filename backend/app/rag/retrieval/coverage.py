"""Bounded expansion of a regulatory requirement section, using published structure only."""

import re

from app.rag.retrieval.hybrid import RetrievedChunk

_BROAD = re.compile("要求|标准|条件|规定|限制|义务")
_SPECIFIC = re.compile(
    r"第[一二三四五六七八九十百千万零〇\d]+条|试行|旧版|原文|全文|公式|废止"
)


def broad_query(query: str) -> bool:
    return bool(_BROAD.search(query) and not _SPECIFIC.search(query))


def neighbours(seed, primary, locations) -> list[int]:
    """Nearby provisions of the same section, plus a scope neighbour in general provisions."""
    seen = {item.id for item in primary}
    general = {item.ordinal + 1 for item in primary if "总则" in item.chapter}
    section, scope = [], []
    for row in locations:
        if row.id in seen:
            continue
        distance = abs(row.ordinal - seed.ordinal)
        if (row.chapter, row.section) == (seed.chapter, seed.section) and distance <= 3:
            section.append((distance, row.ordinal, row.id))
        elif row.ordinal in general and "总则" in row.chapter:
            scope.append(row.id)
    return [item[-1] for item in sorted(section)[:4]] + scope[:1]


async def expand_section(repo, hits, rows, version_ids, query):
    """Do not displace the first two hits or explicit cross-document citations."""
    by_id = {row[0].id: row[0] for row in rows}
    seed = by_id.get(hits[0].chunk_id)
    if not seed or seed.version_id not in version_ids or not seed.section:
        return hits, rows
    if not any(term in seed.section for term in _BROAD.findall(query)):
        return hits, rows
    primary = [
        by_id[hit.chunk_id]
        for hit in hits
        if hit.retrieval_source == "primary"
        and hit.chunk_id in by_id
        and by_id[hit.chunk_id].version_id == seed.version_id
    ]
    if len(primary) < 2 or seed is not primary[0]:
        return hits, rows
    ids = neighbours(seed, primary, await repo.article_locations(seed.version_id))
    extra = [
        row
        for row in await repo.published_with_context(ids)
        if row[1].id == seed.version_id and row[0].id not in by_id
    ]
    available = {row[0].id for row in extra}
    protected = {hit.chunk_id for hit in hits[:2]}
    protected.update(
        hit.chunk_id for hit in hits if hit.retrieval_source == "graph_direct_citation"
    )
    protected.update(item.id for item in primary if item.section == seed.section)
    new_ids = [i for i in ids if i in available][: len(hits) - len(protected)]
    if not new_ids:
        return hits, rows
    remove = [hit.chunk_id for hit in reversed(hits) if hit.chunk_id not in protected][
        : len(new_ids)
    ]
    kept = [hit for hit in hits if hit.chunk_id not in remove]
    floor = min(hit.score for hit in kept)
    additions = [
        RetrievedChunk(
            chunk_id=i,
            score=floor * 0.99**rank,
            retrieval_source="structural_neighbour",
            seed_chunk_id=seed.id,
        )
        for rank, i in enumerate(new_ids, 1)
    ]
    return kept + additions, [*rows, *extra]
