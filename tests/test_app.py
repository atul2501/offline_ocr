"""Storage, API and page-limit rules, end to end with real worker processes. PDFs are generated, so no private files."""
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import psutil
import pymupdf
import pytest
from fastapi.testclient import TestClient

from app import store
from app.config import ROOT, settings

KEY = {"X-API-Key": "test-key-0123456789"}
LINES = ["Acme Widgets Ltd", "1 High Street, Leeds, LS1 4AB", "VAT No: GB 123 4567 82", "Invoice No: AW-2041", "Invoice Date: 03/11/2026",
         "Customer: Example Foods Ltd"]
TABLE = [("Description", "Qty", "Unit Price", "Amount"), ("Blue widget", "2", "50.00", "100.00"), ("Red widget", "4", "25.00", "100.00"),
         ("", "", "Subtotal", "200.00"), ("", "", "VAT 20%", "40.00"), ("", "", "Total", "240.00")]


def make_pdf(pages=1, total_page=1) -> bytes:
    doc = pymupdf.open()
    for n in range(1, pages + 1):
        page = doc.new_page()
        if n == 1:
            for i, t in enumerate(LINES):
                page.insert_text((50, 60 + 18 * i), t)
        if n == total_page:
            for i, r in enumerate(TABLE):
                for x, t in zip((50, 250, 330, 450), r):
                    page.insert_text((x, 220 + 20 * i), t)
        else:
            page.insert_text((50, 500), f"Page {n} holds the general conditions of sale that apply to every order we accept.")
    return doc.tobytes()


@pytest.fixture(scope="module")
def client():
    from app.main import app
    with TestClient(app) as c:
        yield c


def send(client, data, name="a.pdf"):
    r = client.post("/api/v1/invoices", files={"file": (name, data)}, headers=KEY)
    assert r.status_code == 202, r.text
    return r.json()["id"]


def wait(doc_id):
    for _ in range(300):
        if store.get(doc_id)["status"] not in ("queued", "processing"):
            return store.get(doc_id)
        time.sleep(0.1)
    raise AssertionError("timed out")


def test_one_time_view(client):
    doc_id = send(client, make_pdf())
    url = f"/api/v1/invoices/{doc_id}"
    first = client.get(url, headers=KEY)                       # may still be working: that must not use up the view
    wait(doc_id)
    for _ in range(5):
        assert client.get(f"/dashboard/documents/{doc_id}").json()["result"]["id"] == doc_id
        assert client.get(f"/dashboard/documents/{doc_id}/pdf").content[:4] == b"%PDF"
    if first.status_code == 202:
        with ThreadPoolExecutor(8) as ex:                      # many at once: exactly one gets it
            answers = list(ex.map(lambda _: client.get(url, headers=KEY), range(8)))
        assert sorted(a.status_code for a in answers) == [200] + [410] * 7
        first = next(a for a in answers if a.status_code == 200)
    h = first.json()["invoice_header"]
    assert (h["invoice_number"], h["invoice_date"], h["vendor_name"]) == ("AW-2041", "2026-11-03", "Acme Widgets Ltd")
    assert (h["subtotal"], h["tax_amount"], h["total_amount"]) == (200, 40, 240)
    assert [i["amount"] for i in first.json()["line_items"]] == [100, 100]
    assert client.get(url, headers=KEY).status_code == 410
    assert client.get(f"/dashboard/documents/{doc_id}").json()["result"]["id"] == doc_id     # the dashboard keeps it
    assert [client.get(url + "/pdf", headers=KEY).status_code for _ in range(2)] == [200, 410]


def test_only_first_four_pages(client):
    doc_id = send(client, make_pdf(pages=30, total_page=30))
    meta = wait(doc_id)
    result = store.result(doc_id)
    assert (meta["pages_read"], meta["pages_total"]) == (4, 30)
    assert result["invoice_header"]["total_amount"] is None and result["status"] == "needs_review"
    assert "total_not_on_pages_read" in [f["reason"] for f in result["metadata"]["flags"]]


def test_key_and_bad_files(client):
    post = lambda data, headers=KEY: client.post("/api/v1/invoices", files={"file": ("a.pdf", data)}, headers=headers).status_code
    assert post(make_pdf(), {}) == post(make_pdf(), {"X-API-Key": "wrong"}) == 401
    assert client.get("/api/v1/invoices/x", headers=KEY).status_code == 404
    assert post(b"hello") == 415
    assert post(b"%PDF-1.7 broken") == 422
    locked = pymupdf.open(stream=make_pdf()).tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="x", owner_pw="y")
    assert post(locked) == 422
    settings.max_upload_mb, old = 0, settings.max_upload_mb
    assert post(b"%PDF-" + b"x" * 20_000) == 413
    settings.max_upload_mb = old


def test_dashboard_is_open_but_only_for_known_hosts(client):
    assert client.get("/dashboard").status_code == client.get("/dashboard/live").status_code == client.get("/health").status_code == 200
    assert client.get("/dashboard/live", headers={"host": "evil.example"}).status_code == 400


def test_retention_and_restart(client):
    old, unfinished = send(client, make_pdf()), send(client, make_pdf())
    wait(old), wait(unfinished)
    store.update(old, uploaded_at=(datetime.now(timezone.utc) - timedelta(days=31)).isoformat())
    store.update(unfinished, status="processing")
    assert store.load() == [unfinished]
    assert not store.folder(old).exists() and store.folder(unfinished).exists()


def test_restart_on_windows_keeps_names_in_any_script(client, monkeypatch):
    """Windows reads files as cp1252 unless told otherwise. This name cannot be read that way, and its document was deleted."""
    read = store.Path.read_text
    monkeypatch.setattr(store.Path, "read_text", lambda self, encoding="cp1252", errors=None: read(self, encoding, errors))
    meta = store.create("एक बिल.pdf", make_pdf(), 1)
    store.update(meta["id"], status="completed")
    store.load()
    assert store.get(meta["id"])["filename"] == "एक बिल.pdf"


def test_every_file_gets_its_own_ticket(client):
    with ThreadPoolExecutor(8) as ex:                          # also when they arrive together
        ids = list(ex.map(lambda _: store.create("a.pdf", make_pdf(), 1)["id"], range(16)))
    tickets = {i: store.get(i)["ticket"] for i in ids}
    assert len(set(tickets.values())) == 16
    for i in ids:
        store.update(i, status="completed")
    store.update(ids[0], ticket=None)                          # a file from before there were tickets
    store.load()
    assert all(store.get(i)["ticket"] == tickets[i] for i in ids[1:]) and store.get(ids[0])["ticket"] not in [tickets[i] for i in ids[1:]]


def test_crashed_worker_is_replaced(client):
    from app import jobs
    first = send(client, make_pdf())
    wait(first)
    for p in list(jobs._pools["text"]._processes.values()):
        p.kill()
    time.sleep(0.5)
    assert wait(send(client, make_pdf()))["status"] in ("completed", "needs_review")


def test_logs_hold_no_document_text(client):
    text = "".join(f.read_text() for f in settings.log_dir.iterdir())
    assert "Acme" not in text and "AW-2041" not in text
    json.loads(next(settings.data_dir.glob("*/events.jsonl")).read_text().splitlines()[0])


def test_live_view_shows_new_log_lines_once_and_skips_an_unchanged_list(client):
    doc_id = send(client, make_pdf())
    wait(doc_id)
    first = client.get("/dashboard/live").json()
    steps = [x["step"] for x in first["lines"] if x["id"] == doc_id]
    assert steps[:2] == ["uploaded", "started"] and steps[-1] == "check"
    assert [q["lane"] for q in first["queues"]] == ["text", "ocr", "vision"] and not any(q["running"] or q["waiting"] for q in first["queues"])
    again = client.get(f"/dashboard/live?version={first['version']}&log={first['log']}").json()
    assert again["documents"] is None and again["lines"] == []
    client.post("/api/v1/invoices", headers=KEY, files={"file": ("x.pdf", b"nothing")})
    assert [x["step"] for x in client.get(f"/dashboard/live?log={first['log']}").json()["lines"]] == ["refused"]


def test_dashboard_upload_and_clear_only_from_the_page_itself(client):
    page, file = {"X-Dashboard": "1"}, {"file": ("a.pdf", make_pdf())}
    assert client.post("/dashboard/documents", files=file).status_code == client.post("/dashboard/clear?files=1").status_code == 403
    doc_id = client.post("/dashboard/documents", files=file, headers=page).json()["id"]
    wait(doc_id)
    assert client.post("/dashboard/clear?log=1", headers=page).json() == {"removed": 0} and store.get(doc_id)
    store.update(doc_id, status="processing")
    client.post("/dashboard/clear?files=1", headers=page)
    assert store.get(doc_id)                                                    # still being read: it stays
    store.update(doc_id, status="completed")
    assert client.post("/dashboard/clear?files=1", headers=page).json()["removed"] >= 1
    assert not store.folder(doc_id).exists() and client.get(f"/api/v1/invoices/{doc_id}", headers=KEY).status_code == 404


def test_workers_leave_when_the_server_is_killed(tmp_path):
    (tmp_path / "server.py").write_text(
        "import os, time\nfrom app import jobs\n"
        "if __name__ == '__main__':\n    print(jobs._pool('ocr').submit(os.getpid).result(), flush=True)\n    time.sleep(60)")
    server = subprocess.Popen([sys.executable, str(tmp_path / "server.py")], stdout=subprocess.PIPE, text=True, env={**os.environ, "PYTHONPATH": str(ROOT)})
    worker = psutil.Process(int(server.stdout.readline()))
    server.kill()
    server.wait()
    worker.wait(timeout=5)              # raises when it is still there


def test_a_failure_says_where_it_broke_but_not_what_the_document_says(client, caplog):
    from concurrent.futures import Future
    from app import jobs
    doc_id = send(client, make_pdf())
    wait(doc_id)
    broken, error = Future(), ValueError("could not convert 'Acme 9..'")
    error.__cause__ = Exception('File "/x/app/pipeline.py", line 12, in process\n  File "/x/app/extract.py", line 34, in extract\nValueError: Acme 9..')
    broken.set_exception(error)
    jobs._queue["text"].append(doc_id)
    jobs._done(doc_id, "text", None, broken)
    said = store.get(doc_id)["error"]
    assert "ValueError at extract.py:34" in said and "Acme" not in said + caplog.text
