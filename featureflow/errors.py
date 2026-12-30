from __future__ import annotations

from typing import Any


class PathNotAllowedError(Exception):
    pass


class FileTooLargeError(Exception):
    pass


class DiffTooLargeError(Exception):
    pass


class PatchApplyError(Exception):
    pass


class PatchBuildError(Exception):
    attempts: int = 0  # LLM calls made by generate_patch before giving up



class CodedError(Exception):
    """A refusal in the API's error format: ``detail``, a stable ``code`` and extra fields."""

    def __init__(self, code: str, detail: str, *, status: int = 409, **extras: Any) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.status = status
        self.extras = extras
