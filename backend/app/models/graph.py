"""制度关系：版本条文中对其他制度的引用、依据、修订与废止。设计见 docs/knowledge-graph.md。

关系属于来源版本：版本被重新解析时自动识别的关系整体重建，版本删除时级联删除。读取时只采用来源
为已发布版本、且未被管理员驳回的关系，所以制度下架后它发出的关系随之从图中消失。目标可能不在库内，
此时 target_document_id 为空，图中显示为“未收录”制度，目标制度之后入库时由解析任务回填。

管理员复核过的关系（confirmed / rejected）和手工添加的关系在重建时保留：驳回的关系留作墓碑，
防止下一次重建把它重新识别出来。
"""

from datetime import datetime
from typing import Literal, get_args
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Enum,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    SmallInteger,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.mysql import DATETIME
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, utc_now

# cites 引用；based_on 依据其制定；amends 修订；repeals 废止；related 语义相近（推断，非条文所写）
RelationType = Literal["cites", "based_on", "amends", "repeals", "related"]
RELATION_TYPES: tuple[RelationType, ...] = get_args(RelationType)

# rule 规则抽取；semantic 向量相似；llm 模型对规则结果的复核；manual 管理员手工添加
RelationMethod = Literal["rule", "semantic", "llm", "manual"]
RELATION_METHODS: tuple[RelationMethod, ...] = get_args(RelationMethod)

# auto 自动生成、未经复核；confirmed 管理员确认；rejected 管理员驳回（用户不可见）
ReviewStatus = Literal["auto", "confirmed", "rejected"]
REVIEW_STATUSES: tuple[ReviewStatus, ...] = get_args(ReviewStatus)

_BIGINT_ID = BigInteger().with_variant(Integer(), "sqlite")


class DocumentRelation(Base):
    __tablename__ = "document_relations"

    __table_args__ = (
        # 同一版本对同一制度只保留一条（强度最高的关系），提及次数记在 mentions
        UniqueConstraint(
            "source_version_id",
            "target_key",
            name="uq_document_relations_source_target",
        ),
        # 来源版本与来源制度必须一致，删除版本时级联删除其关系
        ForeignKeyConstraint(
            ["source_version_id", "source_document_id"],
            ["document_versions.id", "document_versions.document_id"],
            name="fk_document_relations_source_version",
            ondelete="CASCADE",
        ),
        Index("ix_document_relations_source_document", "source_document_id"),
        Index("ix_document_relations_target_document", "target_document_id"),
        Index("ix_document_relations_target_key", "target_key"),
    )

    id: Mapped[int] = mapped_column(_BIGINT_ID, primary_key=True, autoincrement=True)
    source_version_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True))
    # 冗余保存，便于按制度查询；由复合外键保证与版本一致
    source_document_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True))
    # 解析到库内制度时有值；歧义或未收录时为空
    target_document_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "documents.id", name="fk_document_relations_target", ondelete="SET NULL"
        ),
    )
    # 条文中写下的标题、其规范化比较键（app.graph.normalize.canonical_key）与规范化文号
    target_title: Mapped[str] = mapped_column(String(512))
    target_key: Mapped[str] = mapped_column(String(255))
    target_number: Mapped[str | None] = mapped_column(String(128))

    relation_type: Mapped[str] = mapped_column(
        Enum(*RELATION_TYPES, name="document_relation_type", validate_strings=True)
    )
    # rule：规则抽取；后续可有 semantic、llm
    method: Mapped[str] = mapped_column(
        String(16), default="rule", server_default="rule"
    )
    confidence: Mapped[int] = mapped_column(SmallInteger)
    mentions: Mapped[int] = mapped_column(SmallInteger, default=1, server_default="1")
    # 条文引用的条号，如“第四十六条”
    article: Mapped[str | None] = mapped_column(String(64))

    # 证据：提及处所在切片与原文摘录。切片随版本重新解析而重建，关系同时重建
    evidence_chunk_id: Mapped[int | None] = mapped_column(BigInteger)
    excerpt: Mapped[str] = mapped_column(String(600), default="", server_default="")

    review_status: Mapped[str] = mapped_column(
        Enum(*REVIEW_STATUSES, name="document_relation_review", validate_strings=True),
        default="auto",
        server_default="auto",
    )
    reviewed_by: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "users.id", name="fk_document_relations_reviewed_by", ondelete="SET NULL"
        ),
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    created_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6), default=utc_now)


class RelationMention(Base):
    """关系在条文中的一次提及：哪个切片、引用了对方的哪一条。供条文级下钻。"""

    __tablename__ = "document_relation_mentions"

    __table_args__ = (Index("ix_document_relation_mentions_relation", "relation_id"),)

    id: Mapped[int] = mapped_column(_BIGINT_ID, primary_key=True, autoincrement=True)
    relation_id: Mapped[int] = mapped_column(
        _BIGINT_ID,
        ForeignKey(
            "document_relations.id",
            name="fk_document_relation_mentions_relation",
            ondelete="CASCADE",
        ),
    )
    ordinal: Mapped[int] = mapped_column(SmallInteger)
    # 提及处所在切片；切片随版本重新解析而重建
    chunk_id: Mapped[int | None] = mapped_column(BigInteger)
    # 这一处提及自身的关系类型，可能比关系整体的类型弱
    relation_type: Mapped[str] = mapped_column(String(16))
    # 对方被引用的条号，如“第四十六条”
    cited_article: Mapped[str | None] = mapped_column(String(64))
    excerpt: Mapped[str] = mapped_column(String(600), default="", server_default="")
