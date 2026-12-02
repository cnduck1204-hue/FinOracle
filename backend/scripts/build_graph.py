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
                f"pairs ({semantic.already_related} already related by the text, "
                f"{semantic.duplicates} identical titles skipped as duplicates), "
                f"{semantic.written} relations written"
            )
        if args.llm:
            from app.core.config import GraphLlmSettings
            from app.graph.llm import RelationJudge
            from app.services.graph_llm import refine_relations

            try:
                judge = RelationJudge(GraphLlmSettings())
            except ValueError as error:
                print(f"--llm: {error}", file=sys.stderr)
                return 2
            try:
                refined = await refine_relations(
                    sessions,
                    judge,
                    limit=args.llm_limit,
                    on_progress=lambda task, number, total: print(
                        f"\r[{number}/{total}] llm {task}", end="", flush=True
                    ),
                )
            finally:
                await judge.aclose()
            print(
                f"\nllm: asked {refined.asked}, no usable answer {refined.no_answer}; "
                f"reclassified {refined.reclassified}, agreed {refined.agreed}, "
                f"doubtful {refined.doubtful}, relinked {refined.relinked}"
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
        default=0.75,
        help="semantic: minimum cosine similarity between two documents",
    )
    parser.add_argument(
        "--llm",
        action="store_true",
        help="ask the configured model to double-check rule results "
        "(sends titles and short excerpts to CHAT_BASE_URL)",
    )
    parser.add_argument(
        "--llm-limit",
        type=int,
        default=50,
        help="llm: at most this many questions per task (classification, linking)",
    )
    return asyncio.run(run(parser.parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
