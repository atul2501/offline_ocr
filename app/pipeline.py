"""One document from PDF to result. Runs inside a worker process.

Lanes: text (many at once) -> ocr -> vision (one at a time each). A document moves on only when it needs that model.
"""
import hashlib
import json
import re
import time
from dataclasses import replace
from datetime import date
from pathlib import Path

from . import vlm
from .config import settings
from .extract import extract
from .readers import DEVANAGARI, classify, ocr_page, open_document, read_text, render
from .schema import CONFIDENCE_FIELDS, Header, LineItem, Metadata, Result
from .validate import BILLS, check, grounded
from .values import DIGITS, amount, find_date, row_sums

VERSION = "rules-v1"


def process(path: Path, doc_id: str, filename: str, lane: str, log=lambda step, ms, detail="": None):
    """Returns (result dict, method), or the name of the lane this document has to move to: text -> ocr -> vision."""
    start = step = time.perf_counter()

    def done(name, detail=""):
        nonlocal step
        now = time.perf_counter()
        log(name, round((now - step) * 1000), detail)
        step = now

    doc = open_document(path)
    total_pages, count = len(doc), min(len(doc), settings.max_pages)
    kinds = [classify(doc[i]) for i in range(count)]
    if lane == "text" and "scan" in kinds:
        return "ocr"
    done("route", f"{count} of {total_pages} pages: " + ", ".join(kinds))

    pages = []
    for i, kind in enumerate(kinds):
        if kind == "scan":
            pages.append(ocr_page(doc[i], i + 1))
            done("ocr", f"page {i + 1}, confidence {pages[-1].conf:.2f}")
        elif kind != "blank":
            pages.append(read_text(doc[i], i + 1, kind))
    skipped = total_pages > count
    found = extract(pages, skipped)
    done("extract", f"{len(found.items)} line items")

    # Second look with OCR, about 1-3 s, when the PDF's own text falls short.
    old_ocr = [p for p in pages if p.source == "text_layer"] if not skipped and not (_proven(found) and _vendor(found) and not found.rescued) else []
    lacks = [k for k in ("vendor_address", "vendor_tax_id") if not found.header.get(k)]          # often printed only inside the picture of the letterhead
    picture = lacks and pages and any(i["bbox"][2] - i["bbox"][0] > 60 for i in doc[pages[0].number - 1].get_image_info())
    logo = [p for p in pages[:1] if p.source == "text"] if found.header.get("document_type") in BILLS and (not _vendor(found) or picture) else []
    if old_ocr or logo:
        if lane == "text":
            return "ocr"
        again = list(pages)
        for p in old_ocr:                      # a scanner's own text layer that does not add up: read the page ourselves
            again[pages.index(p)] = ocr_page(doc[p.number - 1], p.number)
        for p in logo:                         # the vendor is only named in a logo: add the text inside pictures
            extra = ocr_page(doc[p.number - 1], p.number, known=p.words)
            again[0] = replace(p, words=p.words + extra.words)
        second = extract(again, skipped)
        done("second look", "scanner text replaced" if old_ocr else "text in pictures added")
        if logo and not old_ocr and _vendor(found):          # everything else was read from the PDF's own text: only fill what it lacks
            for k in lacks:
                if second.header.get(k):
                    found.header[k], found.conf[k] = second.header[k], second.conf.get(k, 0.8)
        elif _quality(second) > _quality(found):
            pages, found = again, second
    h, conf = found.header, found.conf

    # The model is slow, so it only sees scans that do not prove themselves. Handwriting practically never does;
    # clean printed scans do.
    unsure = any(i.get("unsure") for i in found.items)           # the figures add up, but a word in a row was hard to read
    weak = [] if _proven(found) and not unsure else [p for p in pages if p.source == "ocr"]
    lost = h.get("total_amount") is None and h.get("document_type") in BILLS and not skipped
    used_model = False
    if (weak or lost and pages) and vlm.available():
        if lane != "vision":
            return "vision"         # ponytail: OCR runs again there, 1-3 s of 10-35; pass the words along if that ever matters
        answers = []
        for p in weak or pages[:1]:
            answers.append(vlm.read(render(doc[p.number - 1], settings.vlm_max_side)))
            done("vision model", f"page {p.number}, {len(answers[-1].get('rows') or [])} rows")
        used_model = any(answers)
        merge(found, answers, scanned=bool(weak))
    image_pages = [p.number for p in (weak or pages[:1])] if used_model else []

    flags, status = check(h, conf, found.items, found.notes, image_pages=image_pages, pages_skipped=skipped, text=found.text)
    read = [p for p in pages if p.source != "blank"]
    if not read:
        flags.append({"field": "_document", "reason": "no_text_found", "severity": "critical", "detail": None})
        status = "needs_review"
    sources = {p.source for p in read}
    method = "vision" if used_model else "ocr" if "ocr" in sources else "text"
    result = Result(
        id=doc_id, status=status, filename=filename, pdf_url=f"/api/v1/invoices/{doc_id}/pdf", page_count=total_pages,
        document_count_estimate=found.documents, invoice_header=Header(**h),
        line_items=[LineItem(**{k: v for k, v in i.items() if k != "unsure"}) for i in found.items],
        additional_fields=[{"field_name": k, "field_value": v} for k, v in found.extra], tax_details=found.taxes,
        confidence={k: round(conf[k], 2) if h.get(k) is not None and k in conf else None for k in CONFIDENCE_FIELDS},
        metadata=Metadata(
            flags=flags, model_name=settings.vlm_model.removesuffix(".gguf") if used_model else None, prompt_version=VERSION,
            extraction_source=method, avg_ocr_confidence=round(sum(p.conf for p in read) / len(read), 4) if "ocr" in sources else None,
            completed_at=date.today().isoformat(), source_text_hash=hashlib.sha256(found.text.encode()).hexdigest(),
            pdf_sha256=hashlib.sha256(Path(path).read_bytes()).hexdigest(), pages_total=total_pages, pages_read=count,
            languages=found.languages))
    done("check", status)
    result.metadata.processing_time_ms = round((time.perf_counter() - start) * 1000)
    return result.model_dump(), method


def _proven(found) -> bool:
    """The rows add up, and there is a number and a date."""
    h = found.header
    return bool(_balanced(found) and h.get("invoice_number") and h.get("invoice_date"))


def _balanced(found) -> bool:
    return any(_adds_up(found.items, t) for t in row_sums(found.header, found.text))


def _vendor(found) -> bool:
    return bool(found.header.get("vendor_name")) and found.conf.get("vendor_name", 0) >= 0.6


def _quality(found):
    return _proven(found) and not found.rescued, _vendor(found), sum(found.header.get(k) is not None for k in CONFIDENCE_FIELDS)


def _adds_up(items, total) -> bool:
    amounts = [i["amount"] for i in items if i.get("amount") is not None]
    return bool(amounts) and total is not None and abs(sum(amounts) - total) <= max(0.05, 0.0005 * abs(total))


def _rows(rows: list[dict]) -> list[dict]:
    """The model copies figures as text; turn its rows into line items."""
    out = []
    for r in rows:
        r = {k: "" if v in (None, "null") else str(v).translate(DIGITS) for k, v in r.items()}
        text = re.sub(rf"^{len(out) + 1}[.)]\s*", "", r["item"].strip())            # "2) Samosa": a row number
        qty = re.match(r"\s*(\d+(?:[.,]\d+)?)\s*([^\W\d][^\d\s.]*)?\.?\s*$", r["qty"])
        it = {"description": text or None, "quantity": amount(qty[1]) if qty else None, "unit": qty[2] if qty else None,
              "unit_price": amount(r["rate"]), "amount": amount(r["amount"]) or None}
        sum_ = re.match(r"\s*(\d+)\s*[xX×*]\s*(\d+)\s*$", text)          # "50 x 66" written out as a row of its own
        if sum_ and it["amount"] == int(sum_[1]) * int(sum_[2]):
            it |= {"quantity": float(sum_[1]), "unit_price": float(sum_[2])}
            if out and out[-1]["amount"] is None:
                out[-1] |= {k: it[k] for k in ("quantity", "unit_price", "amount")}
                continue
        if it["unit_price"] == it["amount"] and it["quantity"] not in (None, 1):
            it["unit_price"] = None                                         # no rate column: the amount was read twice
        elif it["quantity"] and it["unit_price"] and it["amount"] is None:
            it["amount"] = round(it["quantity"] * it["unit_price"], 2)
        if it["amount"] is not None or it["unit_price"] is not None:
            out.append(it)
    return out


def merge(found, answers: list[dict], scanned: bool):
    """Combine OCR and vision model. Where they differ, arithmetic decides; agreement raises confidence."""
    answers = [a for a in answers if a]
    if not answers:
        return
    h, conf, first = found.header, found.conf, answers[0]

    def choose(key, value, trust=0.7, keep=0.8):
        """Take the model's value unless OCR already has a confident one."""
        if value in (None, ""):
            return
        old = h.get(key)
        if old is not None and str(old).lower() == str(value).lower():
            conf[key] = max(conf.get(key, 0), 0.93)
        elif old is None or conf.get(key, 0) < keep:
            h[key], conf[key] = value, 0.88 if grounded(value, found.text) else trust

    items = [r for a in answers for r in _rows(a.get("rows") or [])]
    total = next((t for a in reversed(answers) if (t := amount(a.get("total") or ""))), None)
    pairs = [(items, total), (items, h.get("total_amount"))]
    if len(found.items) >= len(items):        # fewer rows than the model saw means OCR ran several together
        pairs += [(found.items, total), (found.items, h.get("total_amount"))]
    best = next((p for p in pairs if _adds_up(*p)), None)
    same = [i.get("amount") for i in found.items] == [i["amount"] for i in items]
    if same and _balanced(found):
        # Both read the same rows: OCR is better at figures and codes, the model at handwritten words.
        fits = lambda i: i.get("quantity") and i.get("unit_price") and abs(i["quantity"] * i["unit_price"] - i["amount"]) <= 0.011 and i["unit_price"] == round(i["unit_price"], 2)
        found.items = [{**o, "description": m["description"] or o.get("description"), "unit": o.get("unit") or m["unit"],
                        **({k: m[k] for k in ("quantity", "unit_price")} if fits(m) and not fits(o) else {})} for o, m in zip(found.items, items)]
        found.notes += [(f"line_items[{n}].description", "readers_disagree", "warning", None) for n, m in enumerate(items)
                        if m["description"] and not grounded(m["description"], found.text)]
    elif scanned or not found.items:
        # nothing adds up: the model reads handwriting better than OCR does
        chosen, amount_due = best or (items or found.items, total if total is not None else h.get("total_amount"))
        agree = amount_due is not None and amount_due == h.get("total_amount")
        found.items = [{**i, "line_no": str(n)} for n, i in enumerate(chosen, 1)]
        if amount_due is not None and not agree:
            for k in ("subtotal", "tax_amount", "tax_percent"):
                h.pop(k, None)
            h["total_amount"] = amount_due
        if amount_due is not None:
            c = 0.93 if best and agree else 0.88 if best else 0.75 if agree else 0.5
            if h.get("subtotal") is None:
                h["tax_amount"] = amount(first.get("tax") or "") or 0.0
                h["subtotal"] = round(amount_due - h["tax_amount"], 2)
            conf |= {"total_amount": c, "subtotal": c, "tax_amount": c}
    elif h.get("total_amount") is None and total is not None:
        h["total_amount"], conf["total_amount"] = total, 0.88 if grounded(total, found.text) else 0.5
    name = lambda k: v if re.search(r"[^\W\d_]{3}", v := re.sub(r"^\W*M/s\W*|[^\w.)]+$", "", first.get(k) or "", flags=re.I)) else None
    number = re.sub(r"^.*(?:\bno\b|नं|संख्या|#)\W*", "", (first.get("number") or "").translate(DIGITS), flags=re.I)
    if re.search(r"\d", number) and not re.search(r"\d{10}", number) and not find_date(number):
        choose("invoice_number", number)
    choose("vendor_name", name("vendor"))
    if (name("customer") or "").lower() != (h.get("vendor_name") or "").lower():
        choose("customer_name", name("customer"))
    choose("invoice_date", find_date(first.get("date") or ""), keep=1.1 if scanned else 0.9)
    said = json.dumps(answers, ensure_ascii=False)
    if DEVANAGARI.search(said) and "hi" not in found.languages:
        found.languages.append("hi")
        if conf.get("currency", 0) < 0.7:      # only guessed so far
            h["currency"] = "INR"
