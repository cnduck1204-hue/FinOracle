"""Rebuild the knowledge graph relations from the stored chunks and vectors.

Run after deploying the graph feature to fill in documents parsed earlier, after changing
the extraction rules, or to refresh the semantic neighbours. Each version is rebuilt in its
own transaction and the command can be repeated safely. Reviewed and manual relations are
kept.
"""

import argparse
import asyncio
import sys
from pathlib import Path
from uuid import UUID


async def run(args: argparse.Namespace) -> int:
    from app.core.config import DatabaseSettings
    from app.db.engine import create_engine, create_session_factory
    from app.services.graph_build import rebuild_relations
    from app.services.graph_semantic import SemanticOptions, build_semantic_relations

    engine = create_engine(DatabaseSettings())
    sessions = create_session_factory(engine)
    try:
        if not args.semantic_only:
            result = await rebuild_relations(
                sessions,
                only_published=args.published_only,
                document_id=args.document,
                on_progress=lambda number, total, version_id, count: print(
                    f"[{number}/{total}] {version_id}: {count} relations"
                ),
            )
            print(
                f"rules: {result.relations} relations for {result.versions} versions; "
                f"stored {dict(result.by_type)}, unresolved targets: {result.unresolved}"
            )
        if args.semantic or args.semantic_only:
            from app.rag.indexing import get_vector_store

            semantic = await build_semantic_relations(
                sessions,
                get_vector_store(),
                SemanticOptions(
                    neighbors=args.neighbors, min_similarity=args.min_similarity
                ),
                on_progress=lambda number, total: print(
                    f"\r[{number}/{total}] semantic neighbours", end="", flush=True
                ),
            )
            print(
                f"\nsemantic: {semantic.documents} documents, {semantic.pairs} similar "
                f"pairs ({semantic.already_related} already related by the text), "
                f"{semantic.written} relations written"
            )
    finally:
        await engine.dispose()
    return 0


def main(argv: list[str] | None = None) -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--published-only",
        action="store_true",
        help="rule rebuild: only versions that are currently published",
    )
    parser.add_argument("--document", type=UUID, help="rule rebuild: one document only")
    parser.add_argument(
        "--semantic",
        action="store_true",
        help="after the rule rebuild, also infer semantically similar documents",
    )
    parser.add_argument(
        "--semantic-only", action="store_true", help="only refresh semantic relations"
    )
    parser.add_argument(
        "--neighbors",
        type=int,
        default=5,
        help="semantic: neighbours kept per document",
    )
    parser.add_argument(
        "--min-similarity",
        type=float,
        default=0.80,
        help="semantic: minimum cosine similarity between two documents",
    )
    return asyncio.run(run(parser.parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
