"""Three lanes of worker processes, so handwriting never holds up scans, and scans never hold up digital invoices.

text: several workers, no models.   ocr: one worker.   vision: one worker with the handwriting model, about 2.5 GB.
Every document starts in the text lane and moves on only if it must. The ocr and vision workers are shut down after
IDLE_SECONDS to give the memory back, and started again when needed.
"""
import logging
import multiprocessing
import os
import re
import threading
import time
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool

from . import store
from .config import settings

log = logging.getLogger("ocr")
MAX_ATTEMPTS = 3
_pools: dict[str, ProcessPoolExecutor] = {}
_lock = threading.RLock()
LANES = {"text": "digital text", "ocr": "OCR", "vision": "handwriting"}
_queue: dict[str, list[str]] = {lane: [] for lane in LANES}       # unfinished documents, oldest first
_since: dict[str, float] = {}                                     # when a worker took the document
_last = dict.fromkeys(LANES, 0.0)


def work(doc_id: str, filename: str, lane: str):
    """Runs in a worker process."""
    from .pipeline import process
    store.add_event(doc_id, "started", None, f"in the {LANES[lane]} queue")
    out = process(store.folder(doc_id) / "document.pdf", doc_id, filename, lane,
                  lambda step, ms, detail="": store.add_event(doc_id, step, ms, detail))
    if isinstance(out, str):          # the lane it has to move to
        return out
    result, method = out
    store.write(store.folder(doc_id) / "result.json", result)
    sure = [c for c in result["confidence"].values() if c is not None]
    return {"status": result["status"], "method": method, "time_ms": result["metadata"]["processing_time_ms"],
            "confidence": round(sum(sure) / len(sure), 2) if sure else None,
            "flags": sum(f["severity"] != "info" for f in result["metadata"]["flags"])}


def _leave_with_server():
    """Workers would otherwise stay behind, with the models in memory, when the server is stopped or crashes."""
    def watch():
        multiprocessing.parent_process().join()
        os._exit(0)
    threading.Thread(target=watch, daemon=True).start()


def _workers(lane: str) -> int:
    return settings.text_workers if lane == "text" else 1


def _running(lane: str) -> list[str]:
    """The pools work strictly in order, so the oldest documents are the ones being read now."""
    ids = _queue[lane][:_workers(lane)]
    for i in ids:
        _since.setdefault(i, time.monotonic())
    return ids


def queues() -> list[dict]:
    with _lock:
        return [{"lane": lane, "workers": _workers(lane), "loaded": lane in _pools,
                 "running": [{"id": i, "seconds": round(time.monotonic() - _since[i], 1)} for i in _running(lane)],
                 "waiting": _queue[lane][_workers(lane):]} for lane in LANES]


def _pool(lane: str) -> ProcessPoolExecutor:
    if lane not in _pools:
        _pools[lane] = ProcessPoolExecutor(_workers(lane), mp_context=multiprocessing.get_context("spawn"),
                                           initializer=_leave_with_server)
    return _pools[lane]


def submit(doc_id: str, lane: str = "text") -> None:
    # ponytail: no time limit per document; a PDF that hangs a worker blocks that worker until restart
    with _lock:
        meta = store.update(doc_id, status="processing", lane=lane)
        if meta is None:
            return
        for _ in range(2):
            pool = _pool(lane)
            try:
                future = pool.submit(work, doc_id, meta["filename"], lane)
                break
            except (BrokenProcessPool, RuntimeError):       # it died earlier: start a new one
                _pools.pop(lane, None)
        _queue[lane].append(doc_id)
        _running(lane)
    future.add_done_callback(lambda f: _done(doc_id, lane, pool, f))


def _done(doc_id: str, lane: str, pool, future) -> None:
    if future.cancelled():
        return
    with _lock:
        _queue[lane].remove(doc_id)
        _since.pop(doc_id, None)
        _running(lane)
        _last[lane] = time.monotonic()
    error = future.exception()
    if isinstance(error, BrokenProcessPool):
        with _lock:
            if _pools.get(lane) is pool:
                del _pools[lane]
        attempts = (store.get(doc_id) or {}).get("attempts", 0) + 1
        store.update(doc_id, attempts=attempts)
        store.add_event(doc_id, "worker stopped", None, f"attempt {attempts}")
        if attempts < MAX_ATTEMPTS:
            return submit(doc_id, lane)
    if error:
        # Where it broke, without the message: that can quote the document.
        place = re.findall(r'app/(\w+\.py)", line (\d+)', str(error.__cause__).replace("\\", "/"))
        where = type(error).__name__ + (f" at {place[-1][0]}:{place[-1][1]}" if place else "")
        log.error("%s failed: %s", doc_id, where)
        return fail(doc_id, f"The document could not be processed ({where})")
    if isinstance(future.result(), str):
        store.add_event(doc_id, "moved", None, f"to the {LANES[future.result()]} queue")
        return submit(doc_id, future.result())
    meta = store.update(doc_id, finished_at=store.now(), **future.result())
    if meta:
        log.info("%s %s %s %s ms, %s of %s pages", doc_id, meta["status"], meta["method"], meta["time_ms"],
                 meta["pages_read"], meta["pages_total"])


def fail(doc_id: str, reason: str) -> None:
    from .schema import Result
    meta = store.get(doc_id)
    if not meta:
        return
    store.write(store.folder(doc_id) / "result.json", Result(
        id=doc_id, status="failed", filename=meta["filename"], pdf_url=f"/api/v1/invoices/{doc_id}/pdf", error=reason,
        page_count=meta["pages_total"]).model_dump())
    store.add_event(doc_id, "failed", None, reason)
    store.update(doc_id, status="failed", error=reason, finished_at=store.now())


def release_idle(after: float = settings.idle_seconds) -> None:
    with _lock:
        for lane in ("ocr", "vision"):
            if lane in _pools and not _queue[lane] and time.monotonic() - _last[lane] >= after:
                _pools.pop(lane).shutdown(wait=False)
                log.info("%s worker stopped, its memory is free again", lane)
                store.add_event(None, "service", None, f"{LANES[lane]} reader idle, its memory is free again")


def shutdown() -> None:
    with _lock:
        for pool in _pools.values():
            pool.shutdown(wait=False, cancel_futures=True)
        _pools.clear()
