"""请求/响应模型（Pydantic）。"""
from __future__ import annotations

from pydantic import BaseModel, Field


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    session_id: str | None = Field(default=None, max_length=80)


class CaseIn(BaseModel):
    category: str = "其他"
    question: str
    standard_answer: str = ""
    key_facts: list[str] = Field(default_factory=list)
    expect_refusal: bool = False
    allow_evidence: str = ""
    grading_rule: str = ""
    expected_category: str = ""


class CaseUpdate(BaseModel):
    category: str | None = None
    question: str | None = None
    standard_answer: str | None = None
    key_facts: list[str] | None = None
    expect_refusal: bool | None = None
    allow_evidence: str | None = None
    grading_rule: str | None = None
    expected_category: str | None = None


class RunRequest(BaseModel):
    case_ids: list[str] | None = None


class VerdictIn(BaseModel):
    manual_verdict: str
