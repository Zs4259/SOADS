"""结构化产物契约 ArtifactEnvelope。"""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, Field, field_validator

from app.core.timeutil import UtcDateTime

from .common import SourceRef


class ArtifactEnvelope(BaseModel):
    module_id: str = Field(min_length=1)
    name: str = Field(pattern=r"^[a-z0-9_]{1,64}$")
    title: str = Field(min_length=1)
    generated_at_utc: UtcDateTime | None = None
    as_of_utc: UtcDateTime
    summary: str = ""
    data: Any = Field(default_factory=dict)
    sources: list[SourceRef] = Field(default_factory=list)

    @field_validator("data")
    @classmethod
    def _json_safe(cls, v: Any) -> Any:
        try:
            json.dumps(v, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"data 必须是可 JSON 序列化且不含 NaN/Infinity 的值：{exc}") from exc
        return v
