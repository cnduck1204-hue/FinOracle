"""统一时效策略封装（TemporalPolicy）。

在不破坏单制度至多一个 published 版本唯一约束的前提下，统一表达现行（current）、
历史（historical）、未来未生效（upcoming）和全量（all）四种检索时效模式，
并与既有的 include_repealed / include_not_yet_effective / validity_status 参数向后兼容。
"""

from dataclasses import dataclass, field
from datetime import date
from typing import Literal

from app.db.base import business_today
from app.schemas.ingestion import ValidityStatus
from app.schemas.search import SearchRequest

TemporalMode = Literal["current", "historical", "upcoming", "all"]


@dataclass(frozen=True)
class TemporalPolicy:
    """检索与问答共用的时效过滤策略。"""

    mode: TemporalMode = "current"
    as_of: date = field(default_factory=business_today)
    explicit_validity_status: ValidityStatus | None = None
    include_repealed: bool = False
    include_not_yet_effective: bool = False

    @property
    def effective_as_of(self) -> date | None:
        """需要执行日期边界硬过滤时返回业务日期；否则返回 None。"""
        if self.mode == "upcoming":
            return self.as_of
        if self.explicit_validity_status is not None:
            return None
        if not self.include_repealed or not self.include_not_yet_effective:
            return self.as_of
        return None

    @classmethod
    def from_search_request(
        cls,
        payload: SearchRequest,
        *,
        as_of: date | None = None,
    ) -> "TemporalPolicy":
        today = as_of if as_of is not None else (payload.as_of or business_today())
        if payload.validity_status is not None:
            mode: TemporalMode = (
                "upcoming"
                if payload.validity_status == "not_yet_effective"
                else "historical"
                if payload.validity_status == "repealed"
                else "current"
            )
            return cls(
                mode=mode,
                as_of=today,
                explicit_validity_status=payload.validity_status,
                include_repealed=payload.validity_status == "repealed",
                include_not_yet_effective=payload.validity_status
                == "not_yet_effective",
            )

        if payload.temporal_mode is not None:
            if payload.temporal_mode == "current":
                return cls(
                    mode="current",
                    as_of=today,
                    include_repealed=False,
                    include_not_yet_effective=False,
                )
            if payload.temporal_mode == "upcoming":
                return cls(
                    mode="upcoming",
                    as_of=today,
                    explicit_validity_status="not_yet_effective",
                    include_repealed=False,
                    include_not_yet_effective=True,
                )
            if payload.temporal_mode == "historical":
                return cls(
                    mode="historical",
                    as_of=today,
                    include_repealed=True,
                    include_not_yet_effective=False,
                )
            return cls(
                mode="all",
                as_of=today,
                include_repealed=True,
                include_not_yet_effective=True,
            )

        if payload.include_repealed and payload.include_not_yet_effective:
            inferred: TemporalMode = "all"
        elif payload.include_repealed:
            inferred = "historical"
        else:
            inferred = "current"
        return cls(
            mode=inferred,
            as_of=today,
            include_repealed=payload.include_repealed,
            include_not_yet_effective=payload.include_not_yet_effective,
        )
