"""Background jobs: the single worker thread (PLAN §6.4, issue 6tj.4)."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from organize_music.jobs.worker import Handler, JobContext, JobResult, JobWorker

__all__ = ["Handler", "JobContext", "JobResult", "JobWorker", "app_lifespan", "utcnow"]


def utcnow() -> str:
    """A UTC timestamp for job rows (the worker's clock)."""
    return datetime.now(UTC).isoformat(timespec="seconds")


@asynccontextmanager
async def app_lifespan(worker: JobWorker) -> AsyncIterator[None]:
    """Start the worker with the app: on startup, stop on shutdown (PLAN §6.4)."""
    worker.start()
    try:
        yield
    finally:
        worker.stop()
