"""Accuracy and speed against the answer keys in eval/truth/.

usage: python -m eval.run FOLDER [FOLDER ...] [--only TEXT] [-v]
Each key is <pdf name>.json: {"kind", "lang", "header": {...}, "items": [...]}. Only the fields in the key are scored;
null means the document really has no such value, so inventing one counts as an error.
"""
import argparse
import collections
import json
import re
import statistics
import time
from difflib import SequenceMatcher
from pathlib import Path

from app.pipeline import process

TRUTH = Path(__file__).parent / "truth"
norm = lambda s: re.sub(r"[^\w\u0900-\u097f]", "", str(s)).lower()


def same(want, got) -> bool:
    if want is None or got is None:
        return want is got
    if isinstance(want, (int, float)) and isinstance(got, (int, float)):
        return abs(want - got) < 0.011
    if re.search(r"\d", str(want)):
        return norm(want) == norm(got)
    return SequenceMatcher(None, norm(want), norm(got)).ratio() >= 0.8


def score(truth: dict, result: dict) -> list[tuple[str, bool, object, object]]:
    """(field, correct, wanted, got) for every field in the key."""
    out = [(k, same(v, result["invoice_header"].get(k)), v, result["invoice_header"].get(k)) for k, v in truth["header"].items()]
    if "items" in truth:
        got = list(result["line_items"])
        out.append(("items.count", len(got) == len(truth["items"]), len(truth["items"]), len(got)))
        for n, want in enumerate(truth["items"]):
            # the row in the same place, or the next one with the same amount
            row = next((g for g in got[n:n + 1] + got if g.get("amount") == want["amount"]), got[n] if n < len(got) else {})
            out += [(f"items.{k}", same(v, row.get(k)), v, row.get(k)) for k, v in want.items() if v is not None]
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("folders", nargs="+", type=Path)
    ap.add_argument("--only", default="")
    ap.add_argument("-v", action="store_true")
    a = ap.parse_args()
    files = {f.stem: f for d in a.folders for f in sorted(d.rglob("*")) if f.suffix.lower() == ".pdf"}
    files |= {re.sub(r"^[0-9a-f]{8}-", "", k): f for k, f in files.items()}
    groups, fields, times = (collections.defaultdict(list) for _ in range(3))
    for key in sorted(TRUTH.glob("*.json")):
        truth = json.loads(key.read_text(encoding="utf-8"))
        if key.stem not in files or a.only not in truth["kind"] + " " + key.stem:
            continue
        t = time.perf_counter()
        result, method = process(files[key.stem], "eval", key.stem, "vision")
        took = time.perf_counter() - t
        rows = score(truth, result)
        ok = [r[1] for r in rows]
        for g in (truth["kind"], f"language {truth['lang']}", "all") + (("held out",) if truth.get("held_out") else ()):
            groups[g] += ok
            times[g].append(took)
        for name, good, *_ in rows:
            fields[name].append(good)
        print(f"{100 * sum(ok) / len(ok):5.0f}%  {took:6.2f}s  {method:6}  {key.stem}")
        for name, good, want, got in rows:
            if not good and a.v:
                print(f"           {name}: wanted {want!r}, got {got!r}")
    report = {g: {"accuracy": round(100 * sum(v) / len(v), 1), "documents": len(times[g]), "fields": len(v),
                  "median_seconds": round(statistics.median(times[g]), 2)} for g, v in groups.items()}
    print()
    for g, r in report.items():
        print(f"{g:14} {r['accuracy']:5}%  {r['documents']:3} documents  {r['fields']:4} fields  median {r['median_seconds']} s")
    print("weakest fields:", ", ".join(f"{k} {100 * sum(v) / len(v):.0f}%" for k, v in sorted(fields.items(), key=lambda x: sum(x[1]) / len(x[1]))[:6]))
    if not a.only:
        out = Path(__file__).parent / "reports"
        out.mkdir(exist_ok=True)
        (out / "latest.json").write_text(json.dumps({"date": time.strftime("%Y-%m-%d"), "groups": report}, indent=1))


if __name__ == "__main__":
    main()
