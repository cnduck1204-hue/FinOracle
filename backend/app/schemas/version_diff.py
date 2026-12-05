"""新旧版本条文对比接口的数据结构。"""

from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from app.schemas.ingestion import ValidityStatus

DiffChangeType = Literal["added", "removed", "modified", "unchanged"]


class ComparableVersion(BaseModel):
    id: UUID
    status: Literal["published", "archived"]
    version_note: str | None = None
    document_number: str | None = None
    published_date: date | None = None
    effective_date: date | None = None
    validity_status: ValidityStatus
    chunk_count: int
    created_at: datetime


class ComparableVersionsResponse(BaseModel):
    document_id: UUID
    document_title: str
    items: list[ComparableVersion]


class ArticleDiffItem(BaseModel):
    article: str
    change_type: DiffChangeType
    base_chapter: str = ""
    target_chapter: str = ""
    base_content: str | None = None
    target_content: str | None = None
    diff_lines: list[str] = Field(default_factory=list)


class VersionDiffSummary(BaseModel):
    total_base: int
    total_target: int
    added_count: int
    removed_count: int
    modified_count: int
    unchanged_count: int


class VersionDiffResponse(BaseModel):
    document_id: UUID
    document_title: str
    base_version: ComparableVersion
    target_version: ComparableVersion
    summary: VersionDiffSummary
    items: list[ArticleDiffItem]
