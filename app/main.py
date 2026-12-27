"""HTTP layer. /api/v1/... needs the X-API-Key header; /dashboard is open and never uses up the one-time API view."""
import asyncio
import io
import json
import logging
import secrets
import time
import webbrowser
from contextlib import asynccontextmanager
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path

import pymupdf
from fastapi import FastAPI, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import jobs, store, vlm
from .config import ROOT, settings

log = logging.getLogger("ocr")
PAGE = Path(__file__).with_name("dashboard.html")
REPORT = ROOT / "eval" / "reports" / "latest.json"


def start_logging():
    settings.log_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    file = TimedRotatingFileHandler(settings.log_dir / "app.log", when="midnight", backupCount=settings.retention_days, encoding="utf-8")
    for h in (file, logging.StreamHandler()):
        h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(h)
    log.setLevel(logging.INFO)


async def housekeeping():
    last = time.monotonic()
    while True:
        await asyncio.sleep(30)
        await asyncio.to_thread(jobs.release_idle)
        if time.monotonic() - last > 3600:
            last = time.monotonic()
            if n := await asyncio.to_thread(store.cleanup):
                log.info("removed %d documents older than %d days", n, settings.retention_days)
                store.add_event(None, "service", None, f"removed {n} documents older than {settings.retention_days} days")


async def open_dashboard():
    await asyncio.sleep(3)                         # a dashboard that is still open from last time reconnects within 2 s
    if not app.state.watched:
        await asyncio.to_thread(webbrowser.open, f"http://127.0.0.1:{settings.port}/dashboard")


@asynccontextmanager
async def lifespan(_):
    if len(settings.api_key) < 16:
        raise RuntimeError("Set API_KEY in .env to at least 16 characters (see .env.example)")
    start_logging()
    unfinished = store.load()                      # when the server last stopped
    store.add_event(None, "service", None, f"started, {len(unfinished)} unfinished documents")
    for doc_id in unfinished:
        jobs.submit(doc_id)
    tasks = [asyncio.create_task(housekeeping())]
    if __name__ == "__main__" and settings.open_dashboard:
        tasks.append(asyncio.create_task(open_dashboard()))
    log.info("started, vision model %s", "ready" if vlm.available() else "not installed: handwriting will be weak")
    yield
    for t in tasks:
        t.cancel()
    jobs.shutdown()


app = FastAPI(title="Offline document OCR", version="1", lifespan=lifespan)
app.state.started = store.now()
app.state.watched = False                          # has a dashboard been open since the start?


@app.middleware("http")
async def guard(request: Request, call_next):
    """Runs before the body is read, so an upload without a key or over the limit costs nothing."""
    if request.url.path.startswith("/api/"):
        if not secrets.compare_digest(request.headers.get("x-api-key", "").encode(), settings.api_key.encode()):
            return JSONResponse({"detail": "Missing or wrong X-API-Key"}, 401)
    elif request.method not in ("GET", "HEAD") and "x-dashboard" not in request.headers:
        # No login here, so other websites open in the same browser must not reach upload and clear. They cannot send this header.
        return JSONResponse({"detail": "Only the dashboard can do this"}, 403)
    if request.method == "POST":
        size = request.headers.get("content-length", "")
        if not size.isdigit():
            return JSONResponse({"detail": "Content-Length required"}, 411)
        if int(size) > settings.max_upload_mb * 1_000_000 + 10_000:
            return JSONResponse({"detail": f"Larger than {settings.max_upload_mb} MB"}, 413)
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Cache-Control"] = "no-store"
    return response


app.add_middleware(TrustedHostMiddleware, allowed_hosts=[h.strip() for h in settings.allowed_hosts.split(",")])


def to_pdf(data: bytes) -> tuple[bytes, int]:
    """Check the upload. Images become a one-page PDF, so everything after this handles PDFs only."""
    if data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n":
        from PIL import Image, ImageOps
        out = io.BytesIO()
        ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB").save(out, "PDF", resolution=150, quality=95)
        data = out.getvalue()
    elif b"%PDF-" not in data[:1024]:
        raise HTTPException(415, "Only PDF, JPG and PNG files are accepted")
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        if doc.needs_pass:
            raise HTTPException(422, "The PDF is password protected")
        if not len(doc):
            raise HTTPException(422, "The PDF has no pages")
        return data, len(doc)


def find(doc_id: str) -> dict:
    meta = store.get(doc_id)
    if not meta:
        raise HTTPException(404, "Not found")
    return meta


# ------------------------------------------------------------------ API
@app.post("/api/v1/invoices", status_code=202)
@app.post("/dashboard/documents", status_code=202, include_in_schema=False)
def upload(file: UploadFile):
    name = Path(file.filename or "document").name[:200]
    try:
        pdf, pages = to_pdf(file.file.read())
    except Exception as e:
        error = e if isinstance(e, HTTPException) else HTTPException(422, "The file is damaged or not readable")
        store.add_event(None, "refused", None, f"{name}: {error.detail}")
        raise error from None
    meta = store.create(name, pdf, pages)
    store.add_event(meta["id"], "uploaded", None, f"{len(pdf) // 1024} KB")
    jobs.submit(meta["id"])
    return {"id": meta["id"], "status": "queued", "result_url": f"/api/v1/invoices/{meta['id']}"}


@app.get("/api/v1/invoices/{doc_id}")
def read_once(doc_id: str):
    meta = find(doc_id)
    if meta["status"] in ("queued", "processing"):
        return JSONResponse({"id": doc_id, "status": meta["status"]}, 202)
    result = store.result(doc_id)
    if not store.claim(doc_id, "api_viewed_at"):
        raise HTTPException(410, "Already read. The result can be read once through the API")
    store.add_event(doc_id, "read by API")
    return result


@app.get("/api/v1/invoices/{doc_id}/pdf")
def pdf_once(doc_id: str):
    find(doc_id)
    if not store.claim(doc_id, "pdf_viewed_at"):
        raise HTTPException(410, "Already read. The PDF can be read once through the API")
    return FileResponse(store.folder(doc_id) / "document.pdf", media_type="application/pdf")


@app.get("/health")
def health():
    return {"status": "ok", "vision_model": vlm.available()}


# ------------------------------------------------------------------ dashboard
@app.get("/", include_in_schema=False)
def home():
    return RedirectResponse("/dashboard")


@app.get("/dashboard", include_in_schema=False)
def dashboard():
    return FileResponse(PAGE, headers={"Content-Security-Policy": "default-src 'self'; script-src 'unsafe-inline'; "
                                       "style-src 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'"})


@app.get("/dashboard/live", include_in_schema=False)
def live(version: int = -1, log: int = 0):
    """Everything on the front page. The document list is left out when nothing changed since `version`."""
    app.state.watched = True
    now, (log, lines) = store.version, store.read_activity(log)
    return {"started": app.state.started, "version": now, "documents": store.all_docs() if version != now else None, "queues": jobs.queues(), "log": log, "lines": lines,
            "retention_days": settings.retention_days, "max_upload_mb": settings.max_upload_mb, "accuracy": json.loads(REPORT.read_text(encoding="utf-8")) if REPORT.exists() else None}


@app.post("/dashboard/clear", include_in_schema=False)
def clear(files: bool = False, log: bool = False, models: bool = False):
    """Files that are still waiting or being read stay."""
    removed = store.remove(lambda m: m["status"] not in ("queued", "processing")) if files else 0
    if log:
        store.activity().unlink(missing_ok=True)
    if models:
        jobs.release_idle(after=0)
    if removed:
        store.add_event(None, "service", None, f"{removed} files deleted from the dashboard")
    return {"removed": removed}


@app.get("/dashboard/documents/{doc_id}", include_in_schema=False)
def document(doc_id: str):
    meta = find(doc_id)
    done = (store.folder(doc_id) / "result.json").exists() and meta["status"] not in ("queued", "processing")
    return {"meta": store.with_days_left(meta), "events": store.events(doc_id), "result": store.result(doc_id) if done else None}


@app.get("/dashboard/documents/{doc_id}/pdf", include_in_schema=False)
def document_pdf(doc_id: str):
    find(doc_id)
    return FileResponse(store.folder(doc_id) / "document.pdf", media_type="application/pdf")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=settings.host, port=settings.port, access_log=False)
