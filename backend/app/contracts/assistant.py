"""AI 助手契约：能力、规则版/模板+AI 简报、LLM 问答。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.core.timeutil import UtcDateTime

from .common import SourceRef


class AssistantCapabilities(BaseModel):
    brief_available: bool = True
    llm_configured: bool = False
    suggested_prompts: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)


class BriefResponse(BaseModel):
    mode: Literal["rules", "hybrid"] = "rules"
    markdown: str
    generated_at_utc: UtcDateTime
    as_of_utc: UtcDateTime
    sources: list[SourceRef] = Field(default_factory=list)


class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=500)

    @field_validator("question")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        text = v.strip()
        if not text:
            raise ValueError("question 不能为空")
        return text


class ChatResponse(BaseModel):
    mode: Literal["llm"] = "llm"
    answer_markdown: str
    generated_at_utc: UtcDateTime
    as_of_utc: UtcDateTime
    context_modules: list[str] = Field(default_factory=list)
    sources: list[SourceRef] = Field(default_factory=list)
