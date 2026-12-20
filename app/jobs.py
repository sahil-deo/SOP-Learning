"""Background jobs: queued, run concurrently (bounded), and report their current stage.

Jobs are asyncio tasks. The blocking work (model calls, file IO) runs in worker threads, so the server stays
responsive and several uploads can be processed at the same time. A semaphore caps how many run at once; extra
jobs wait in the "queued" state.
"""
import asyncio
import threading
import time
import uuid
import weakref

from . import config
from .errors import AppError, Conflict, report
from .store import store

JOB_TTL_SECONDS = 3600

_slots_by_loop: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
_tasks: set = set()
_live_ids: set[str] = set()
_active: dict[str, str] = {}  # lock_key -> job_id, so the same thing isn't processed twice at once
_lock = threading.Lock()


def _get_slots() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    sem = _slots_by_loop.get(loop)
    if sem is None:
        sem = asyncio.Semaphore(config.MAX_CONCURRENT_JOBS)
        _slots_by_loop[loop] = sem
    return sem


def active_job(lock_key: str) -> str | None:
    with _lock:
        return _active.get(lock_key)


def fail_orphaned_jobs() -> int:
    """Mark persisted queued/running jobs that have no live task (e.g. after a restart) as failed."""
    with _lock:
        live = set(_live_ids)
    err = AppError(
        "This job was interrupted when the server restarted.",
        hint="Dismiss it or try again.",
        retryable=True,
    ).payload()
    count = 0
    for job in store.list("jobs"):
        if job["status"] in ("queued", "running") and job["id"] not in live:
            job["status"] = "error"
            job["error"] = err
            job["finished_at"] = time.time()
            store.put("jobs", job["id"], job)
            count += 1
    return count


def start(user: dict, label: str, kind: str, fn, lock_key: str | None = None, reuse: bool = False,
          conflict_error: AppError | None = None) -> str:
    """Queue fn(progress) and return its job id. Must be called from the event loop.

    With lock_key, acquisition is atomic: if reuse=True an already-active job for the same key is returned,
    otherwise conflict_error (or Conflict) is raised.
    """
    job_id = uuid.uuid4().hex[:12]
    with _lock:
        if lock_key:
            existing = _active.get(lock_key)
            if existing:
                if reuse:
                    return existing
                raise conflict_error or Conflict("This operation is already in progress.")
            _active[lock_key] = job_id
        _live_ids.add(job_id)

    try:
        for old in store.list("jobs"):
            if old["status"] not in ("queued", "running") and old["started_at"] < time.time() - JOB_TTL_SECONDS:
                store.delete("jobs", old["id"])

        store.put("jobs", job_id, {"user_id": user["id"], "label": label, "kind": kind, "status": "queued",
                                   "stages": [], "result": None, "error": None, "started_at": time.time(),
                                   "finished_at": None})
        task = asyncio.get_running_loop().create_task(_run(job_id, fn, lock_key))
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)
    except BaseException:
        with _lock:
            _live_ids.discard(job_id)
            if lock_key and _active.get(lock_key) == job_id:
                _active.pop(lock_key, None)
        raise
    return job_id


async def _run(job_id: str, fn, lock_key: str | None) -> None:
    def update(**changes):
        job = store.get("jobs", job_id)
        if not job:
            return
        job.update(changes)
        store.put("jobs", job_id, job)

    def progress(text: str):
        job = store.get("jobs", job_id)
        if not job:
            return
        update(stages=job["stages"] + [{"text": text, "at": time.time() - job["started_at"]}])

    try:
        async with _get_slots():
            update(status="running")
            result = await asyncio.to_thread(fn, progress)
        update(status="done", result=result, finished_at=time.time())
    except Exception as e:
        update(status="error", error=report(e).payload(), finished_at=time.time())
    finally:
        with _lock:
            _live_ids.discard(job_id)
            if lock_key and _active.get(lock_key) == job_id:
                _active.pop(lock_key, None)


def view(job: dict) -> dict:
    elapsed = (job["finished_at"] or time.time()) - job["started_at"]
    return {"id": job["id"], "label": job["label"], "kind": job["kind"], "status": job["status"],
            "stages": job["stages"], "elapsed": elapsed, "error": job["error"],
            "result": job["result"] if job["status"] == "done" else None}


def list_for(user_id: str, kind: str | None = None) -> list[dict]:
    jobs = [j for j in store.list("jobs", user_id=user_id) if kind in (None, j["kind"])]
    return [view(j) for j in sorted(jobs, key=lambda j: j["started_at"], reverse=True)]
