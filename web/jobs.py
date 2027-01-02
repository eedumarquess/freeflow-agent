"""Work that outlives the request that asked for it: one job at a time in the whole server."""

from __future__ import annotations

import contextvars
import logging
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

from featureflow.errors import CodedError
from featureflow.projects import get_projects_dir
from featureflow.time_utils import utc_now_iso

MAX_ERROR_CHARS = 500
_T = TypeVar("_T")
logger = logging.getLogger(__name__)


@dataclass
class _Job:
    root: Path
    run_id: str
    started_at: str
    node: str | None = None
    node_started_at: str | None = None

    @property
    def key(self) -> tuple[Path, str]:
        return self.root, self.run_id


def _busy(root: Path, run_id: str | None) -> CodedError:
    base = get_projects_dir()
    project = root.relative_to(base).as_posix() if root.is_relative_to(base) else None
    message = f"Run {run_id} is still being worked on" if run_id else "Another request is still changing this project"
    return CodedError("job_running", message, project=project, run_id=run_id)


class JobRunner:
    """The running job and the last error of each run are kept in memory only."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._job: _Job | None = None
        self._holds: list[tuple[Path, str | None]] = []  # synchronous requests writing right now
        self._errors: dict[tuple[Path, str], str] = {}

    def start(
        self,
        root: Path,
        run_id: str,
        prepare: Callable[[], _T],
        work: Callable[[Callable[[str], None]], None],
    ) -> _T:
        """Takes the slot, runs ``prepare`` here and ``work`` in a thread; returns what ``prepare`` did."""
        job = _Job(root.resolve(), run_id, utc_now_iso())
        with self._lock:
            if self._job is not None:
                raise _busy(self._job.root, self._job.run_id)
            for held_root, holder in self._holds:
                if held_root == job.root:
                    raise _busy(held_root, holder)
            self._job = job
        try:
            prepared = prepare()
            with self._lock:
                self._errors.pop(job.key, None)
            # The thread has to see the project selected for this request.
            context = contextvars.copy_context()
            threading.Thread(target=context.run, args=(self._run, job, work), daemon=True).start()
        except BaseException:
            with self._lock:
                self._job = None
            raise
        return prepared

    def _run(self, job: _Job, work: Callable[[Callable[[str], None]], None]) -> None:
        def _on_node(name: str) -> None:
            with self._lock:
                job.node, job.node_started_at = name, utc_now_iso()

        error: str | None = None
        try:
            work(_on_node)
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"[:MAX_ERROR_CHARS]
            logger.exception("Background work on run %s failed", job.run_id)
        finally:
            with self._lock:
                if error is not None:
                    self._errors[job.key] = error
                self._job = None

    @contextmanager
    def hold(self, root: Path, run_id: str | None = None) -> Iterator[None]:
        """Wraps a synchronous request that changes a repository.

        Refused while a job works on that same one, and no job starts on it until the request ends.
        """
        entry = (root.resolve(), run_id)
        with self._lock:
            if self._job is not None and self._job.root == entry[0]:
                raise _busy(self._job.root, self._job.run_id)
            self._holds.append(entry)
        try:
            yield
        finally:
            with self._lock:
                self._holds.remove(entry)

    def activity(self, root: Path, run_id: str) -> dict[str, Any]:
        key = (root.resolve(), run_id)
        with self._lock:
            job = self._job if self._job is not None and self._job.key == key else None
            return {
                "running": job is not None,
                "node": job.node if job else None,
                "node_started_at": job.node_started_at if job else None,
                "started_at": job.started_at if job else None,
                "error": None if job else self._errors.get(key),
            }
