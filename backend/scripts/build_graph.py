"""Rebuild the knowledge graph relations from the stored chunks.

Run after deploying the graph feature to fill in documents parsed earlier, or after
changing the extraction rules. Each version is rebuilt in its own transaction and the
command can be repeated safely.
"""

import argparse
import asyncio
import sys
from pathlib import Path
from uuid import UUID


async def rebuild(only_published: bool, document: UUID | None) -> int:
    from app.core.config import DatabaseSettings
    from app.db.engine import create_engine, create_session_factory
    from app.services.graph_build import rebuild_relations

    engine = create_engine(DatabaseSettings())
    try:
        result = await rebuild_relations(
            create_session_factory(engine),
            only_published=only_published,
            document_id=document,
            on_progress=lambda number, total, version_id, count: print(
                f"[{number}/{total}] {version_id}: {count} relations"
            ),
        )
    finally:
        await engine.dispose()
    print(f"done: {result.relations} relations written for {result.versions} versions")
    print(f"stored: {dict(result.by_type)}, unresolved targets: {result.unresolved}")
    return 0


def main(argv: list[str] | None = None) -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--published-only",
        action="store_true",
        help="only rebuild versions that are currently published",
    )
    parser.add_argument("--document", type=UUID, help="only this document's versions")
    args = parser.parse_args(argv)
    return asyncio.run(rebuild(args.published_only, args.document))


if __name__ == "__main__":
    raise SystemExit(main())
