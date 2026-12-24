from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class PlannerOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    change_request_md: str = Field(min_length=1)
    test_plan_md: str = Field(min_length=1)


class ProposedStepOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    file: str = Field(min_length=1)
    intent: str = Field(min_length=1)
    reason: str = Field(min_length=1)


class ProposerOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    steps: list[ProposedStepOutput] = Field(default_factory=list)


class CodeEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    old_text: str = Field(min_length=1)
    new_text: str


class FileChange(BaseModel):
    """``modify`` carries edits; ``create`` carries the whole content."""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1)
    action: Literal["modify", "create"]
    edits: list[CodeEdit] | None = None
    content: str | None = None

    @model_validator(mode="after")
    def _check_shape(self) -> "FileChange":
        if self.action == "modify" and (not self.edits or self.content is not None):
            raise ValueError("modify requires a non-empty 'edits' and no 'content'")
        if self.action == "create" and (self.content is None or self.edits):
            raise ValueError("create requires 'content' and no 'edits'")
        return self


class CodeChangesOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    files: list[FileChange] = Field(min_length=1)


class DiagnosisOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str = Field(min_length=1)
    likely_cause: str = Field(min_length=1)
    suggested_fix: str = Field(min_length=1)
    fix_target: Literal["code", "tests"]


class ReviewOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    verdict: Literal["approve", "concerns"]
    issues: list[str] = Field(default_factory=list)
