"""可选的 Pipeline。新增方案时在 build_pipelines 中组合入库和检索两部分。"""

from functools import lru_cache

from app.core.config import (
    ParsingSettings,
    get_embedding_settings,
    get_parsing_settings,
    get_rerank_settings,
    get_vector_store_settings,
    get_visual_settings,
)
from app.rag import DEFAULT_INGEST
from app.rag.indexing import (
    EmbeddingProvider,
    MilvusVectorStore,
    VectorStore,
    get_query_embedding,
    get_vector_store,
)
from app.rag.indexing.page_store import PageVectorStore
from app.rag.indexing.text_index import TextIndexer, plain_entries
from app.rag.indexing.visual_embedding import VisualEmbeddingProvider
from app.rag.indexing.visual_index import StoredPageIndexer, VisualIndexer
from app.rag.pipelines.base import IngestPipeline, Pipeline
from app.rag.pipelines.errors import pipeline_not_found
from app.rag.pipelines.graph_hybrid import GraphHybridRetriever
from app.rag.pipelines.page_images import PageImageParser
from app.rag.pipelines.pdf_blocks import PdfBlockParser
from app.rag.pipelines.structured import StructuredParser
from app.rag.retrieval import HybridRetriever
from app.rag.retrieval.visual import VisualHybridRetriever, VisualOnlyRetriever

STRUCTURED_PIPELINE = "structured-hybrid"
GRAPH_HYBRID_PIPELINE = "graph-hybrid"
GRAPH_RERANK_PIPELINE = "graph-hybrid-rerank"
VISUAL_PIPELINE = "pdf-block-visual"
BLOCK_INGEST = "pdf-block"
IMAGE_PIPELINE = "page-image-visual"
IMAGE_INGEST = "page-image"


class PipelineRegistry:
    def __init__(self, pipelines: list[Pipeline], *, default: str) -> None:
        self._pipelines = {pipeline.name: pipeline for pipeline in pipelines}
        self._default = default
        self._ingests = {
            pipeline.ingest.name: pipeline.ingest for pipeline in pipelines
        }

    @property
    def default(self) -> Pipeline:
        return self._pipelines[self._default]

    def all(self) -> list[Pipeline]:
        return list(self._pipelines.values())

    def get(self, name: str | None) -> Pipeline:
        pipeline = self._pipelines.get(name or self._default)
        if pipeline is None:
            raise pipeline_not_found()
        return pipeline

    def ingest(self, name: str | None) -> IngestPipeline:
        ingest = self._ingests.get(name or "")
        if ingest is None:
            raise pipeline_not_found()
        return ingest


def build_pipelines(
    *,
    parsing: ParsingSettings,
    embedding: EmbeddingProvider,
    store: VectorStore,
    block_store: VectorStore,
    visual: VisualEmbeddingProvider,
    pages: PageVectorStore,
    image_pages: PageVectorStore,
    rerank_configured: bool = False,
) -> PipelineRegistry:
    structured_ingest = IngestPipeline(
        DEFAULT_INGEST,
        StructuredParser(parsing),
        (TextIndexer(embedding, store),),
    )
    structured = Pipeline(
        name=STRUCTURED_PIPELINE,
        label="条文结构化检索",
        description="按条文切片，支持 OCR 和多种格式，向量与关键词两路融合；引用精确到条号。",
        ingest=structured_ingest,
        retrieval=HybridRetriever(embedding, store),
    )
    graph_hybrid = Pipeline(
        name=GRAPH_HYBRID_PIPELINE,
        label="图谱增强检索",
        description="在条文混合检索基础上沿制度关系图谱做 1 跳扩展，自动补入直接援引条文及上位法/修订关联条文。",
        ingest=structured_ingest,
        retrieval=GraphHybridRetriever(embedding, store),
    )
    graph_rerank = Pipeline(
        name=GRAPH_RERANK_PIPELINE,
        label="图谱增强 + 精排",
        description="在图谱增强检索基础上接入条文级 Cross-Encoder 精排，用于高精度对照与消融验证。",
        ingest=structured_ingest,
        retrieval=GraphHybridRetriever(embedding, store),
        unavailable_reason=None if rerank_configured else "未配置精排服务",
    )
    block_visual = Pipeline(
        name=VISUAL_PIPELINE,
        label="版面视觉检索",
        description="按 PDF 文本块切分并保留坐标，向量、关键词与页面视觉三路融合；不做 OCR。",
        ingest=IngestPipeline(
            BLOCK_INGEST,
            PdfBlockParser(),
            (
                TextIndexer(embedding, block_store, entries=plain_entries),
                VisualIndexer(visual, pages),
            ),
        ),
        retrieval=VisualHybridRetriever(embedding, block_store, visual, pages),
        unavailable_reason=None if visual.configured else "未配置视觉编码服务",
    )
    page_image = Pipeline(
        name=IMAGE_PIPELINE,
        label="纯图片检索",
        description="所有格式都转成页面图片，只用图片建索引和检索，结果返回页面图片；不抽取文字。",
        ingest=IngestPipeline(
            IMAGE_INGEST,
            PageImageParser(parsing, ingest=IMAGE_INGEST, render_dpi=visual.render_dpi),
            (StoredPageIndexer(visual, image_pages, ingest=IMAGE_INGEST),),
        ),
        retrieval=VisualOnlyRetriever(visual, image_pages),
        unavailable_reason=None if visual.configured else "未配置视觉编码服务",
    )
    return PipelineRegistry(
        [structured, graph_hybrid, graph_rerank, block_visual, page_image],
        default=STRUCTURED_PIPELINE,
    )


def create_pipelines(
    embedding: EmbeddingProvider, store: VectorStore
) -> PipelineRegistry:
    """按配置创建全部 Pipeline；只建立对象，首次使用时才连接外部服务。"""
    vector_settings = get_vector_store_settings()
    embedding_settings = get_embedding_settings()
    visual_settings = get_visual_settings()
    rerank_settings = get_rerank_settings()
    return build_pipelines(
        parsing=get_parsing_settings(),
        embedding=embedding,
        store=store,
        block_store=MilvusVectorStore(
            vector_settings,
            model=embedding_settings.embedding_model,
            dimension=embedding_settings.embedding_dimension,
            namespace=BLOCK_INGEST,
        ),
        visual=VisualEmbeddingProvider(visual_settings),
        pages=PageVectorStore(
            vector_settings,
            namespace=BLOCK_INGEST,
            model=visual_settings.visual_model,
            dimension=visual_settings.visual_dimension,
        ),
        image_pages=PageVectorStore(
            vector_settings,
            namespace=IMAGE_INGEST,
            model=visual_settings.visual_model,
            dimension=visual_settings.visual_dimension,
        ),
        rerank_configured=rerank_settings.configured,
    )


@lru_cache
def get_pipeline_registry() -> PipelineRegistry:
    """API 进程内共用；worker 用 create_pipelines 创建自己的实例。"""
    return create_pipelines(get_query_embedding(), get_vector_store())
