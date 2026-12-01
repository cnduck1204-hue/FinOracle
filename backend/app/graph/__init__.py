"""制度关系图谱：从条文抽取制度之间的关系，并把被提及的制度解析到库内制度。

本包只含不依赖数据库的纯函数，数据库访问见 app.repositories.graph 与 app.services。
"""

from app.graph.extract import (
    AMENDS,
    BASED_ON,
    CITES,
    REPEALS,
    ChunkText,
    ExtractedRelation,
    Occurrence,
    extract_relations,
)
from app.graph.normalize import canonical_key, extract_number, is_generic
from app.graph.resolve import TitleIndex

__all__ = [
    "AMENDS",
    "BASED_ON",
    "CITES",
    "REPEALS",
    "ChunkText",
    "ExtractedRelation",
    "Occurrence",
    "TitleIndex",
    "canonical_key",
    "extract_number",
    "extract_relations",
    "is_generic",
]
