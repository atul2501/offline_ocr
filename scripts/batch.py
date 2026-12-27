"""Send every PDF, JPG and PNG in a folder through the running service and print a summary.

usage: python scripts/batch.py FOLDER [--out DIR]
--out saves each result as DIR/<same path>.json. That reads it through the API, so it uses up the one-time view.
"""
import argparse
import collections
import json
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.config import settings  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder", type=Path)
    ap.add_argument("--out", type=Path)
    a = ap.parse_args()
    files = [f for f in sorted(a.folder.rglob("*")) if f.suffix.lower() in (".pdf", ".jpg", ".jpeg", ".png")]
    start, ids, refused = time.perf_counter(), {}, []
    with httpx.Client(base_url=f"http://127.0.0.1:{settings.port}", headers={"X-API-Key": settings.api_key}, timeout=60) as api:
        for f in files:
            r = api.post("/api/v1/invoices", files={"file": (f.name, f.read_bytes())})
            if r.status_code == 202:
                ids[r.json()["id"]] = f
            else:
                refused.append((f, r.json().get("detail")))
        print(f"{len(ids)} uploaded in {time.perf_counter() - start:.1f} s, {len(refused)} refused", flush=True)
        while True:
            docs = [d for d in api.get("/dashboard/live").json()["documents"] if d["id"] in ids]
            left = sum(d["status"] in ("queued", "processing") for d in docs)
            if not left:
                break
            print(f"\r{left} left  ", end="", flush=True)
            time.sleep(1)
        took = time.perf_counter() - start
        if a.out:
            for i, f in ids.items():
                target = (a.out / f.relative_to(a.folder)).with_suffix(".json")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(json.dumps(api.get(f"/api/v1/invoices/{i}").json(), ensure_ascii=False, indent=2), encoding="utf-8")

    times = collections.defaultdict(list)
    for d in docs:
        times[d.get("method") or "failed"].append(d.get("time_ms") or 0)
    print(f"\r{len(docs)} documents in {took:.1f} s")
    for m, t in times.items():
        print(f"  {m:7} {len(t):4}  average {sum(t) / len(t) / 1000:6.2f} s  slowest {max(t) / 1000:6.2f} s")
    print("  status ", dict(collections.Counter(d["status"] for d in docs)))
    for f, why in refused:
        print("  refused", f, "-", why)
    for d in sorted(docs, key=lambda d: -(d.get("time_ms") or 0))[:5]:
        print(f"  slowest {(d.get('time_ms') or 0) / 1000:6.2f} s  {ids[d['id']].name}")


if __name__ == "__main__":
    main()
