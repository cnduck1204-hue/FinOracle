"""Rebuild the knowledge graph relations from the stored chunks and vectors.

Run after deploying the graph feature to fill in documents parsed earlier, after changing
the extraction rules, or to refresh the semantic neighbours. Each version is rebuilt in its
own transaction and the command can be repeated safely. Reviewed and manual relations are
kept.

When DEEPSEEK_API_KEY is configured the configured model also reads the text of every
version (and double-checks unresolved references), on top of the rules; --no-llm turns
that off. Text sent to the model goes to CHAT_BASE_URL.
"""

import argparse
import asyncio
import sys
from pathlib import Path
from uuid import UUID


async def run(args: argparse.Namespace) -> int:
    from app.core.config import DatabaseSettings, GraphLlmSettings
    from app.db.engine import create_engine, create_session_factory
    from app.services.graph_build import rebuild_relations
    from app.services.graph_llm_extract import create_judge
    from app.services.graph_semantic import SemanticOptions, build_semantic_relations

    llm_settings = GraphLlmSettings()
    judge = None
    if not (args.no_llm or args.semantic_only):
        judge = create_judge(llm_settings)
        if judge is None:
            print(
                "model review skipped: set DEEPSEEK_API_KEY (and GRAPH_LLM_ENABLED=true) "
                "to let the model read the text",
                file=sys.stderr,
            )

    engine = create_engine(DatabaseSettings())
    sessions = create_session_factory(engine)
    try:
        if not args.semantic_only:
            result = await rebuild_relations(
                sessions,
                only_published=args.published_only,
                document_id=args.document,
                judge=judge,
                llm_settings=llm_settings,
                on_progress=lambda number, total, version_id, count: print(
                    f"[{number}/{total}] {version_id}: "
                    + (
                        f"{count} relations"
                        if count >= 0
                        else "kept as is (model read incomplete)"
                    )
                ),
            )
            print(
                f"rules: {result.relations} relations for {result.versions} versions; "
                f"stored {dict(result.by_type)}, unresolved targets: {result.unresolved}"
            )
            if judge is not None:
                print(
                    f"model read: {result.llm_asked} requests ({result.llm_failed} without "
                    f"a usable answer), {result.llm_mentions} references checked against "
                    f"the text"
                )
                if result.llm_kept:
                    print(
                        f"kept {result.llm_kept} versions unchanged because the model "
                        f"did not read them completely; run again later"
                        + (
                            f" (model unavailable: {result.llm_unavailable} - check "
                            f"DEEPSEEK_API_KEY and the account balance)"
                            if result.llm_unavailable
                            else ""
                        ),
                        file=sys.stderr,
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
        if judge is not None and judge.unavailable is None:
            from app.services.graph_llm import refine_relations

            refined = await refine_relations(
                sessions,
                judge,
                limit=args.llm_limit,
                on_progress=lambda task, number, total: print(
                    f"\r[{number}/{total}] llm {task}", end="", flush=True
                ),
            )
            print(
                f"\nllm: asked {refined.asked}, no usable answer {refined.no_answer}; "
                f"reclassified {refined.reclassified}, agreed {refined.agreed}, "
                f"doubtful {refined.doubtful}, relinked {refined.relinked}"
            )
    finally:
        if judge is not None:
            await judge.aclose()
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
        "--no-llm",
        action="store_true",
        help="rules only: do not let the model read the text or double-check results",
    )
    parser.add_argument(
        "--llm-limit",
        type=int,
        default=50,
        help="llm: at most this many questions per follow-up task "
        "(re-classification, linking unresolved references)",
    )
    return asyncio.run(run(parser.parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
