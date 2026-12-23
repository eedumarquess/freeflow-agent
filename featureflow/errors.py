from __future__ import annotations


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

