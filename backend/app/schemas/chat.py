from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    StringConstraints,
    computed_field,
    model_validator,
)

from app.schemas.search import SearchDocument, SearchVersion

ChatStatus = Literal["answered", "partial", "insufficient_evidence"]


class EvidenceReview(BaseModel):
    """描述出处与待核对项，不对答案的事实正确性评分。"""

    state: Literal["linked", "needs_review", "insufficient"]
    notes: list[str]


class ChatAttachmentResponse(BaseModel):
    id: UUID
    file_name: str
    file_type: str
    char_count: int
    page_count: int | None = None
    ocr_used: bool = False
    truncated: bool = False
    excerpt: str


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)
    ]
    document_ids: list[UUID] | None = Field(default=None, min_length=1, max_length=200)
    attachment_ids: list[UUID] | None = Field(default=None, min_length=1, max_length=3)
    session_id: UUID | None = Field(default=None, description="省略时创建本人会话")
    request_id: UUID | None = None

    @model_validator(mode="after")
    def validate_request_id(self) -> "ChatRequest":
        if self.request_id is not None and self.session_id is None:
            raise ValueError("请求标识需要会话")
        return self


class ChatSource(BaseModel):
    chunk_id: int
    document: SearchDocument
    version: SearchVersion
    chapter: str
    section: str
    article: str
    heading: str
    page_start: int | None
    page_end: int | None


class ChatChunkCitation(ChatSource):
    kind: Literal["chunk"] = "chunk"
    number: int


class ChatVersionMetadata(SearchVersion):
    validity_checked_at: date | None


class ChatVersionReference(BaseModel):
    kind: Literal["version"] = "version"
    document: SearchDocument
    version: ChatVersionMetadata


class ChatVersionCitation(ChatVersionReference):
    number: int


ChatCitation = ChatChunkCitation | ChatVersionCitation


class ChatProgress(BaseModel):
    stage: Literal["retrieving", "generating"]


ChatToolName = Literal[
    "search_knowledge",
    "get_article",
    "get_document_status",
    "get_related_documents",
    "compare_document_versions",
    "calculate_regulatory_ratio",
    "get_document_outline",
    "reuse_answer_evidence",
]
ChatStepState = Literal["running", "completed", "failed", "interrupted"]


class ChatModelStep(BaseModel):
    attempt: int = Field(gt=0)
    state: ChatStepState


class ChatToolStep(BaseModel):
    id: str
    tool: ChatToolName
    state: ChatStepState
    target: str | None = None
    summary: str | None = None


ChatExecutionStep = ChatModelStep | ChatToolStep


class ChatAnswerDelta(BaseModel):
    text: str


class ChatCardPlaceholder(BaseModel):
    """Ephemeral hint emitted while an unclosed ui:* card fence is streaming."""

    kind: str | None = None


class ChatToolPreview(BaseModel):
    """Ephemeral preview emitted from a tool receipt (never persisted)."""

    tool_id: str
    kind: Literal["ui:version-diff", "ui:calculator", "ui:deadline"]
    spec: dict | None = None


class VerifiedSummary(BaseModel):
    """Only constructed by the source-bound deterministic delivery path."""

    kind: Literal["decision", "article", "status"]
    title: str
    metrics: list[tuple[str, str]] = Field(default_factory=list, max_length=4)


class ChatReference(ChatSource):
    content: str


class AnswerCheck(BaseModel):
    """One bounded claim in this completed answer, not an answer-wide verdict."""

    subject: str
    state: Literal[
        "verified", "conflict", "insufficient", "unchecked", "not_applicable"
    ]
    detail: str
    citations: list[int] = Field(default_factory=list)


class ChatResponse(BaseModel):
    as_of: date | None = Field(default=None, exclude_if=lambda v: v is None)
    checks: list[AnswerCheck] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    verified: VerifiedSummary | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    status: ChatStatus
    answer: str
    citations: list[ChatCitation] = Field(default_factory=list)
    evidence_review: EvidenceReview | None = Field(
        default=None, exclude_if=lambda v: v is None
    )


class ChatParagraph(BaseModel):
    verified: VerifiedSummary | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    text: str
    citations: list[ChatCitation]
    # Not a new event, history field or client assertion. Only the deterministic
    # producer can attach the same review it will hand to finish_turn.
    _review: ChatResponse | None = PrivateAttr(default=None)

    def with_review(self, response: ChatResponse) -> "ChatParagraph":
        refs = {c.number for c in self.citations}
        if (
            self.verified is not None
            and self.verified == response.verified
            and self.text == response.answer
            and self.citations == response.citations
            and response.status == "answered"
            and response.as_of
            and response.evidence_review
            and response.evidence_review.state == "linked"
            and not response.evidence_review.notes
            and response.checks
            and all(
                check.state == "verified"
                and check.citations
                and refs.issuperset(check.citations)
                for check in response.checks
            )
        ):
            self._review = response
        return self

    def reviewed_frame(self) -> dict:
        data = self.model_dump(mode="json")
        if self._review:
            data.update(
                self._review.model_dump(
                    mode="json",
                    include={"as_of", "checks", "status", "evidence_review"},
                )
            )
        return data


ChatTurnEnd = Literal["completed", "interrupted", "failed"]


class ChatTurn(BaseModel):
    id: UUID
    question: str
    state: Literal["running"] | ChatTurnEnd
    result: ChatResponse | None = None
    execution: list[ChatExecutionStep] = Field(default_factory=list)

    @computed_field
    @property
    def tool_steps(self) -> list[ChatToolStep]:
        return [step for step in self.execution if isinstance(step, ChatToolStep)]


class ChatSessionCreated(BaseModel):
    id: UUID


class ChatSessionSummary(ChatSessionCreated):
    title: str
    archived: bool
    pinned: bool
    updated_at: AwareDatetime


class ChatSessionList(BaseModel):
    items: list[ChatSessionSummary]
    next_cursor: str | None = None


class ChatSessionUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: (
        Annotated[
            str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)
        ]
        | None
    ) = None
    archived: bool | None = None
    pinned: bool | None = None

    @model_validator(mode="after")
    def has_changes(self) -> "ChatSessionUpdate":
        if self.title is None and self.archived is None and self.pinned is None:
            raise ValueError("请提供会话标题、归档状态或置顶状态")
        return self


class ChatSessionHistory(ChatSessionSummary):
    turns: list[ChatTurn]
    through_seq: int
    next_before_seq: int | None = None
