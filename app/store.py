"""Documents on disk, one folder each: document.pdf, result.json, meta.json, events.jsonl. No database.

meta.json is also held in memory; only the server process writes it. Workers write result.json and events.jsonl.
Every event also goes to activity.jsonl, the live log of all documents in the dashboard.
"""
import json
import os
import re
import shutil
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .config import settings

_lock = threading.RLock()
_docs: dict[str, dict] = {}
version = 0                         # goes up with every change, so the dashboard only fetches the list when it has to
now = lambda: datetime.now(timezone.utc).isoformat(timespec="milliseconds")
folder = lambda doc_id: settings.data_dir / doc_id


def write(path: Path, data) -> None:
    """All or nothing, so a crash never leaves half a file."""
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def load() -> list[str]:
    """Read every document at startup. Returns the ids that were not finished."""
    settings.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    with _lock:
        _docs.clear()
        for d in settings.data_dir.iterdir():
            if not re.fullmatch(r"[0-9a-f-]{36}", d.name):
                continue
            try:
                _docs[d.name] = json.loads((d / "meta.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):          # the upload was cut off before it was accepted
                shutil.rmtree(d, ignore_errors=True)
        for m in sorted(_docs.values(), key=lambda m: m["uploaded_at"]):
            if not m.get("ticket"):                # from before there were tickets
                update(m["id"], ticket=_next_ticket())
    cleanup()
    return [i for i, m in _docs.items() if m["status"] in ("queued", "processing")]


def _next_ticket() -> int:
    return 1 + max((m.get("ticket") or 0 for m in _docs.values()), default=0)


def create(filename: str, pdf: bytes, pages_total: int) -> dict:
    doc_id = str(uuid.uuid4())
    folder(doc_id).mkdir(mode=0o700)
    (folder(doc_id) / "document.pdf").write_bytes(pdf)
    meta = {"id": doc_id, "filename": filename, "status": "queued", "uploaded_at": now(), "size": len(pdf),
            "pages_total": pages_total, "pages_read": min(pages_total, settings.max_pages), "attempts": 0,
            "api_viewed_at": None, "pdf_viewed_at": None}
    with _lock:                                    # two uploads at once must not get the same ticket
        return update(doc_id, _new=meta | {"ticket": _next_ticket()})


def update(doc_id: str, _new: dict | None = None, **changes) -> dict | None:
    with _lock:
        meta = _new or _docs.get(doc_id)
        if meta is None:
            return None
        global version
        version += 1
        meta = {**meta, **changes}
        write(folder(doc_id) / "meta.json", meta)
        _docs[doc_id] = meta
        return meta


def get(doc_id: str) -> dict | None:
    return _docs.get(doc_id)


def all_docs() -> list[dict]:
    with _lock:
        docs = list(_docs.values())
    return sorted(map(with_days_left, docs), key=lambda m: m["uploaded_at"], reverse=True)


def with_days_left(meta: dict) -> dict:
    age = datetime.now(timezone.utc) - datetime.fromisoformat(meta["uploaded_at"])
    return {**meta, "days_left": max(0, settings.retention_days - age.days)}


def claim(doc_id: str, marker: str) -> bool:
    """The one-time API view. True for the first caller only, even when two ask at once."""
    with _lock:
        if _docs[doc_id].get(marker):
            return False
        update(doc_id, **{marker: now()})
        return True


def result(doc_id: str) -> dict:
    return json.loads((folder(doc_id) / "result.json").read_text(encoding="utf-8"))


def add_event(doc_id: str | None, step: str, ms: int | None = None, detail: str = "") -> None:
    """One log line. Never put document text in it. Without a doc_id it is about the service itself."""
    event = {"at": now(), "step": step, "ms": ms, "detail": detail}
    for path, line in ((doc_id and folder(doc_id) / "events.jsonl", event), (activity(), {"id": doc_id, **event})):
        try:
            if path:
                with open(path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(line, ensure_ascii=False) + "\n")
        except FileNotFoundError:
            pass                                   # removed by the cleanup in the meantime


def activity() -> Path:
    return settings.data_dir / "activity.jsonl"


def read_activity(after: int) -> tuple[int, list[dict]]:
    """Log lines written after a position in the file, and the new position. The first call gets about the last 500 lines."""
    if not activity().exists():
        return 0, []
    with open(activity(), "rb") as f:
        size = f.seek(0, os.SEEK_END)
        if not 0 < after <= size:                  # first call, or the file was trimmed since
            after = max(0, size - 80_000)
        f.seek(after)
        data = f.read()
    data = data[:data.rfind(b"\n") + 1]            # a line that is being written now comes with the next call
    lines = []
    for raw in data.splitlines():
        try:
            lines.append(json.loads(raw))
        except ValueError:
            pass                                   # cut at the start
    return after + len(data), lines


def events(doc_id: str) -> list[dict]:
    path = folder(doc_id) / "events.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def cleanup() -> int:
    """Delete documents older than RETENTION_DAYS."""
    limit = datetime.now(timezone.utc) - timedelta(days=settings.retention_days)
    old = remove(lambda m: datetime.fromisoformat(m["uploaded_at"]) < limit)
    if activity().exists():
        lines = activity().read_text(encoding="utf-8").splitlines(keepends=True)
        keep = [x for x in lines if (at := re.search(r'"at": "([^"]+)"', x)) and datetime.fromisoformat(at[1]) >= limit]
        if len(keep) < len(lines):                 # ponytail: a line written in this very moment can get lost here, never in events.jsonl
            tmp = activity().with_suffix(".tmp")
            tmp.write_text("".join(keep), encoding="utf-8")
            os.replace(tmp, activity())
    return old


def remove(chosen) -> int:
    """Delete the documents for which chosen(meta) is true, with their files. Returns how many."""
    global version
    with _lock:
        ids = [i for i, m in _docs.items() if chosen(m)]
        for i in ids:
            shutil.rmtree(folder(i), ignore_errors=True)
            del _docs[i]
        version += len(ids)
    return len(ids)
