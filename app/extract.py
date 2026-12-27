"""Generic field extraction from positioned words. Uses labels, geometry and arithmetic only: no supplier templates."""
import re
from collections import Counter
from dataclasses import dataclass, field, replace

from .config import settings
from .readers import DEVANAGARI, Page
from .values import (CODES, CUR, DATE, DIGITS, adjustments, amount, currency_of, find_date, gstin_ok, gstins, iban_ok, repair_handwritten_date,
                     row_sums, uk_vat_ok, words_to_number)

I = re.IGNORECASE


@dataclass(slots=True)
class Seg:
    """A run of words with no wide gap: one table cell, one label, or one label with its value."""
    text: str
    x0: float
    y0: float
    x1: float
    y1: float
    page: int
    row: int
    conf: float
    cell: tuple | None = None      # (top, bottom) ruled lines around it

    @property
    def h(self):
        return self.y1 - self.y0


@dataclass
class Found:
    header: dict = field(default_factory=dict)
    conf: dict = field(default_factory=dict)
    items: list[dict] = field(default_factory=list)
    extra: list[tuple[str, str]] = field(default_factory=list)
    taxes: list[dict] = field(default_factory=list)
    notes: list[tuple[str, str, str, str | None]] = field(default_factory=list)  # field, reason, severity, detail
    text: str = ""
    languages: list[str] = field(default_factory=list)
    rescued: bool = False                      # rows found by their sums, against what the heading said
    documents: int = 1


# ------------------------------------------------------------------ layout
CODE = r"[A-Z]{3}|[ICS]GST|UTGST|T|S|Each|A"            # currency, tax type or unit in a cell of its own: no description
MONEY = re.compile(r"[₹£€$]?\d[\d,]*\.\d\d")


def _borders(p: Page) -> list[tuple]:
    """Ruled lines (y, x0, x1) wide enough to part table rows. Often drawn cell by cell, so touching pieces are joined first."""
    level, lines = [], []
    for y, x0, x1 in sorted(p.across):
        level.append((level[-1][0] if level and y - level[-1][0] < 1.5 else y, x0, x1))
    for y, x0, x1 in sorted(level):
        if lines and lines[-1][0] == y and x0 - lines[-1][2] < 2:
            lines[-1] = (y, lines[-1][1], max(x1, lines[-1][2]))
        else:
            lines.append((y, x0, x1))
    return [ln for ln in lines if ln[2] - ln[1] > 0.4 * p.width]


def _cell(across, x, y):
    """The ruled lines straight above and below a point."""
    ys = [ly for ly, x0, x1 in across if x0 - 2 <= x <= x1 + 2]
    top, bottom = max((ly for ly in ys if ly <= y), default=None), min((ly for ly in ys if ly > y), default=None)
    return None if top is None or bottom is None else (top, bottom)


def _drawn_columns(p: Page):
    """"| 38.00 | 18% |": in a table drawn with characters each "|" is a column line, no text. A "|" with none above or below it is left alone."""
    at = lambda w, i: w.x0 + (w.x1 - w.x0) * i / len(w.text)
    bars = [(at(w, m.start() + 0.5), w.y0, w.y1) for w in p.words for m in re.finditer(r"\|", w.text)]
    lines = [b for b in bars if sum(abs(b[0] - o[0]) < 3 for o in bars) > 2]
    if not lines:
        return p.words, p.down
    words = [replace(w, text=m[0], x0=at(w, m.start()), x1=at(w, m.end())) for w in p.words for m in re.finditer(r"[^|]+", w.text)]
    return words, [*p.down, *lines]


def layout(pages: list[Page]) -> list[list[Seg]]:
    rows: list[list[Seg]] = []
    for p in pages:
        across = _borders(p)
        words, down = _drawn_columns(p)
        lines: list[list] = []
        for w in sorted(words, key=lambda w: (w.y0 + w.y1) / 2):
            mid, h = (w.y0 + w.y1) / 2, max(w.y1 - w.y0, 1)
            for ln in reversed(lines[-6:]):
                r = ln[0]
                if abs(mid - (r.y0 + r.y1) / 2) < 0.45 * min(h, max(r.y1 - r.y0, 1)):
                    ln.append(w)
                    break
            else:
                lines.append([w])
        lines.sort(key=lambda l: min(w.y0 + w.y1 for w in l))
        for ln in lines:
            ln.sort(key=lambda w: w.x0)
            segs, cur = [], [ln[0]]
            for a, b in zip(ln, ln[1:]):
                gap, mid = b.x0 - a.x1, (a.y0 + a.y1) / 2
                if gap > 0.85 * max(min(a.y1 - a.y0, b.y1 - b.y0), 4) or any(a.x1 - 1.5 <= x <= b.x0 + 1.5 and y0 <= mid <= y1 for x, y0, y1 in down):
                    segs.append(cur)
                    cur = []
                cur.append(b)
            segs.append(cur)
            # "391.00 1 391.00 18% IGST 70.38 461.38": nothing but figures, so these are columns with hardly a gap
            segs = [part for s in segs for part in ([[w] for w in s] if sum(bool(MONEY.fullmatch(w.text)) for w in s) > 1 and all(
                amount(w.text.rstrip("%")) is not None or re.fullmatch(CODE, w.text) for w in s) else [s])]
            n = len(rows)
            rows.append([Seg(re.sub(r"\b([CSI]|UT)(?:\.\s?| )G\.?\s?S\.?\s?T\b\.?", r"\1GST", " ".join(w.text for w in s).translate(DIGITS)), s[0].x0, min(w.y0 for w in s), max(w.x1 for w in s),
                             max(w.y1 for w in s), p.number, n, min(w.conf for w in s),
                             _cell(across, (s[0].x0 + s[-1].x1) / 2, (s[0].y0 + s[0].y1) / 2) if across else None) for s in segs])
    return rows


def _neighbours(rows, seg: Seg, below: int = 4):
    """(distance, segment) candidates for the value of a label: right on the row, then below."""
    row = rows[seg.row]
    right = [s for s in row if s.x0 >= seg.x1 - 1]
    for i, s in enumerate(right[:2]):
        yield i + (s.x0 - seg.x1) / 110, s
    mid = (seg.y0 + seg.y1) / 2
    for j in (seg.row - 1, seg.row + 1):          # same visual line, split by scan jitter
        if 0 <= j < len(rows) and rows[j][0].page == seg.page:
            for s in rows[j]:
                if s.x0 >= seg.x1 - 1 and abs((s.y0 + s.y1) / 2 - mid) < 0.85 * max(seg.h, 5):
                    yield 0.3 + (s.x0 - seg.x1) / 110, s
                    break
    seen = 0
    for r in rows[seg.row + 1:seg.row + 12]:
        if r[0].page != seg.page or r[0].y0 - seg.y1 > 6 * max(seg.h, 6):
            break
        for s in r:
            if min(s.x1, seg.x1) - max(s.x0, seg.x0) > 0 or abs(s.x0 - seg.x0) < 12:
                yield 1.2 + seen * 0.8, s
                seen += 1
                break
        if seen >= below:
            break


def _labelled(rows, pattern: str, parse, below: int = 3, veto: str | None = None):
    """Best (score, value, seg) for a label regex. The value may follow in the same segment, to the right, or below."""
    rx, bad, out = re.compile(pattern, I), re.compile(veto, I) if veto else None, []
    for row in rows:
        for seg in row:
            for m in rx.finditer(seg.text):
                if bad and bad.search(seg.text[max(0, m.start() - 18):m.start()] + "~" + seg.text[m.end():m.end() + 6]):
                    continue
                rest = seg.text[m.end():].lstrip(" .:#-–=")
                v = parse(rest) if rest else None
                if v is not None:
                    out.append((0.0 + seg.row / 1000, v, seg))
                    break
                if len(rest) > 25:
                    continue
                for d, s in _neighbours(rows, seg, below):
                    v = parse(s.text.lstrip(" .:#-–="))
                    if v is not None:
                        out.append((0.2 + d + seg.row / 1000, v, s))
                        break
    out.sort(key=lambda t: t[0])
    return out


# ------------------------------------------------------------------ ids and dates
_NOT_ID = re.compile(r"^(?:date|page|vat|tax|to|from|no|number|details?|total|due|address|unit|n/?a|gbr?|po|ref)$", I)


def _id(text: str) -> str | None:
    text = re.sub(r"^(?:no|number|num|nr)\b[.:\s]*", "", text.strip(), flags=I)
    if re.match(r"\d[\d,]*\.\d\d\b(?![/-])|\d{1,3}(?:,\d{2,3})+\b", text):          # money
        return None
    m = re.match(r"[A-Za-z0-9][\w/\-.()]*", text)
    if not m:
        return None
    t = m.group().rstrip(".-/(),")
    if t.count("(") != t.count(")"):
        t = t.split("(")[0]
    # "SIN 53325": a short letter prefix split from its digits
    p = re.match(r"([A-Z]{2,4})\s+(\d{3,})\b", text)
    if p and not _NOT_ID.match(p[1]):
        t = p[1] + p[2]
    if not re.search(r"\d", t) or len(t) < 2 or len(t) > 32 or _NOT_ID.match(t):
        return None
    if re.fullmatch(r"\d{1,4}", t) and re.match(r"\d+[,\s]+[A-Za-z]{3,}", text) or re.fullmatch(r"\d+(?:st|nd|rd|th)", t, I):      # a street number, "1st Floor"
        return None
    if find_date(text[:14]) and re.match(r"\d", t) or re.fullmatch(r"\d+[.,]\d\d", t):
        return None
    return t


def _po(text: str) -> str | None:
    text = re.sub(r"^(?:(?:PO|P\.O\.|no|number)(?:[\s.:#]+-?\s*)|PO-?(?=\d{8}))", "", text.strip(), flags=I)         # "PO: 77120", "PO4500012345"; but PO-77120 is the number itself
    v = _id(text)
    return v if v and len(re.sub(r"\D", "", v)) >= 4 else None


AND_DATE = r"(?:\.?\s*(?:&|and|/)\s*(?:date|dt|series)\b)?"          # "Bill No & Date: 2529"
INVOICE_FULL = rf"(?<!e-)\b(?:tax |vat |sales |hire )?invoice\s*(?:no\b|number|num\b|nr\b|#|id\b){AND_DATE}[.:]*"
INVOICE_NO = (INVOICE_FULL + r"|\binv\.?\s*(?:no\b|number|#)[.:]*|(?<!way )\bbill\s*(?:no\b|number|#|kramank|sankhya)" + AND_DATE + r"[.:]*|^bill\s*:|\b(?:serial )?(?:no|number)\.? of (?:the )?(?:invoice|bill)\b[.:]*|\bmemo\s*no\b[.:]*|\b(?:credit|debit) note\s*(?:no\b|number|#)[.:]*"
              r"|(?:बिल|चालान|इनवॉइस|बीजक|पावती)\s*(?:नं|संख्या|क्रमांक|क्र)\.?|क्रमांक")
INVOICE_OTHER = r"(?<!way )\b(?:invoice|inv|bill|memo|voucher|receipt|doc(?:ument)?)\b\.?(?: of supply)?(?:\s*/\s*(?:bill|invoice|challan|ref))?[\s-]*(?:(?:serial|s[rl]|ref(?:erence)?)\b\.?\s*)?(?:no\b\.?(?:\s*(?:&|and|/)\s*(?:date|dt|series)\b)?|nbr\b|num\b|number\b|nr\b|#|id\b|code\b|ref(?:erence)?\b)[.:]*|\b(?:billing document|(?:fee|sales|service) note|fee bill|receipt|voucher|folio|document|doc\.?)\s*(?:no\b|number|#|:)[.:]*|\binvoice ref(?:erence)?\b[.:]*"
INVOICE_WEAK = r"(?<!e-)(?<!retail )(?<!date of )\b(?:vat |tax )?invoice\b(?! ?(?:date|dt|raised|issued|created|generated|total|value|amount|amt)\b)\s*:?|\b(?:credit|debit) note\b\s*(?:no|number)?[.:]*|^(?:serial |s\.?)?no\s*[.:]+"


NOT_BILL = r"\b(?:l?p[./]?\s?o\b|order|vat|tax|gst\w*|pan|tin|cin|reg\w*|lic\w*|phone|tel|mob\w*|fax|account|a/c|ac|bank|sort|ifsc|swift|vehicle|truck|lr|e-?way|challan|delivery|despatch|dispatch|customer|client|party|vendor|supplier|site|job(?! card)|contract|shop|plot|unit|flat|gala|table|token|state|pin|post|hsn|sac|batch|sr|s|page|irn|ack\w*|quot\w*|estimate|container|bl|awb)\b"


def _invoice_number(rows, table=()):
    """table: row numbers of the item table. An invoice number in there usually refers to some other invoice."""
    veto = r"(?:original|against|quote|quotation|account|a/c|ref\.?\s*:)"
    c = _labelled(rows, INVOICE_FULL, _id, 3, veto=veto) or _labelled(rows, INVOICE_NO, _id, 3, veto=veto) or _labelled(rows, INVOICE_OTHER, _id, 1, veto=veto)
    if c:
        # The same number is usually printed more than once: prefer repeats, then closeness.
        count = {}
        for _, v, _ in c:
            count[v] = count.get(v, 0) + 1
        return max(c, key=lambda t: min(count[t[1]], 3) * 0.3 - t[0] - 3 * (t[2].row in table))
    c = _labelled(rows, INVOICE_WEAK, _id, 2, veto=r"(?:reg|vat|tax|phone|tel|mob|account|a/c|gst|pan|lic|shop|road|unit|plot|order|contract|\bp\.?\s?o\b)")
    beside_date = lambda s: any(re.match(r"(?:date|dated|dt)\b", q.text, I) for q in rows[s.row])       # "No. 89 ... Date 1.12.26" in a bill book
    c = [x for x in c if x[2].row not in table and (re.search(r"\d{3}", x[1]) or beside_date(x[2]))]
    if c:
        return c[0]
    c = _labelled(rows, r"^reference\b|^document (?:no|number)", _id, 2)
    if c := [x for x in c if re.match(r"(?:inv|si|sin)", x[1], I)]:
        return c[0]
    # "Booking ID", "Transaction No": the one number beside the date that is not known to be something else
    dated = {s.row for r in rows[:table[0] if table else len(rows) // 2] for s in r if find_date(s.text)}
    c = _labelled(rows[:table[0] if table else len(rows) // 2], rf"^(?![A-Za-z ./&-]{{0,24}}?{NOT_BILL})[A-Za-z][A-Za-z ./&-]{{0,24}}?\s?(?:\bno\b|\bnum\b|\bnumber\b|\bid\b|#|\bcode\b)\s*[.:]*", lambda t: _id(t) if re.search(r"\d", t) else None, 1)
    c = [x for x in c if any(abs(x[2].row - d) < 3 for d in dated)]
    return (1.6, *c[0][1:]) if len({x[1] for x in c}) == 1 else None


def _date_after_label(text):
    return find_date(text[:40]) or (repair_handwritten_date(text) if len(text) < 14 else None)


def _said(rows, s: Seg) -> str:
    """What the page says about the value in s: the words before it, else those on its left, else those above."""
    m = DATE.search(s.text)
    if m and re.search(r"[A-Za-z]{2}", s.text[:m.start()]):
        return s.text[:m.start()]
    left = [q for q in rows[s.row] if q.x1 <= s.x0 + 1 and s.x0 - q.x1 < 130 and re.search(r"[A-Za-z]{2}", q.text) and not find_date(q.text)]
    if left:
        return left[-1].text
    return next((q.text for q in (rows[s.row - 1] if s.row else ()) if q.page == s.page and min(q.x1, s.x1) > max(q.x0, s.x0)), "")


def _dates(rows, h, conf, heading=None):
    """heading: the row of the table heading. "Date" there belongs to the items."""
    date_veto = r"(?:last |due|order|delivery|irn|ack|expir|from|period|po |print|lr |travel|week|sales )"
    # "Invoice Date" and its value may be split across table columns, so search wider below the label.
    c = _labelled(rows, r"\b(?:invoice|inv|bill(?:ing)?|issue)\.?\s*(?:date|dt)\b|\btax point\b|\bdate of (?:invoice|issue|bill)\b|\bissued on\b", _date_after_label, 5)
    c = c or _labelled(rows, r"\b(?:dated?|dt|tarikh|tareekh|dinank)\b\s*[:.]?|दिनांक|तारीख|तिथि", _date_after_label, 3, veto=date_veto)
    c = [x for x in c if heading is None or x[2].row <= heading] or _labelled(rows, r"\b(?:departure|check[- ]?out)\b", _date_after_label, 1)
    if c:
        h["invoice_date"], conf["invoice_date"] = c[0][1], c[0][2].conf * (0.98 if c[0][0] < 2 else 0.85)
    c = _labelled(rows, r"\b(?:payment )?due\s*(?:date|on|by)?\b\s*:?|\bpay(?:ment)? by\b|\bpayment due\b|\bpay(?:able)? (?:by|before|on)\b|\blast date (?:of|for) pay\w*|\bno later than\b", _date_after_label, 3)
    flat = " ".join(s.text for r in rows for s in r)          # "payable on or" / "before 15 March 2031": a sentence runs over the line end
    if not c and (m := re.search(r"\b(?:payable|due|please pay|to be paid|settle)\b[^.:]{0,30}\b(?:by|before|on)\s+(?=\d|[A-Z][a-z]{2})", flat)) and (d := find_date(flat[m.end():m.end() + 22])):
        c = [(1.0, d, rows[0][0])]
    if c:
        h["due_date"], conf["due_date"] = c[0][1], c[0][2].conf * 0.95
    # Whatever the label is called: each date above the table with the words before, beside or above it.
    said = [(d, _said(rows, s)) for r in rows[:heading] for s in r if (d := find_date(s.text))]
    if not h.get("due_date") and (c := [d for d, t in said if re.search(r"\bdue\b|\bpay|\bpaid by|\b(?:remit|clear|deposit) (?:by|before)\b|settle|\blast date\b|\bcredit (?:period|till|up|expires)", t, I) and d >= h.get("invoice_date", d)]):
        h["due_date"], conf["due_date"] = c[0], 0.9
        if h.get("invoice_date") == c[0]:
            del h["invoice_date"]
    if h.get("invoice_date", h.get("due_date")) == h.get("due_date"):
        if c := [d for w in (r"\b(?:invoice|inv|bill|issue|raise|document)", r"^\W*(?:date|dt|dtd)\b|\bsupply\b") for d, t in said if re.search(w, t, I) and not re.search(r"\bdue\b|\bpay|\bpaid by|\b(?:remit|clear|deposit) (?:by|before)\b|settle|\blast date\b|\bcredit (?:period|till|up|expires)|order", t, I)]:
            h["invoice_date"], conf["invoice_date"] = c[0], 0.9
    if "invoice_date" not in h:
        top = [d for r in rows[:len(rows) // 2 + 3] for s in r if (d := find_date(s.text)) and d != h.get("due_date")]
        if top:
            h["invoice_date"], conf["invoice_date"] = min(top, key=lambda d: (-top.count(d), top.index(d))), 0.6
    text = "\n".join(" ".join(s.text for s in r) for r in rows)
    m = re.search(r"period[^\n]{0,25}?(\d\S*(?:\s\w{3,9}\s\d{4})?)\s*(?:to|-|–)\s*(\d\S*(?:\s\w{3,9}\s\d{4})?)", text, I)
    if m and (a := find_date(m[1])) and (b := find_date(m[2])):
        h["invoice_period_from"], h["invoice_period_to"] = a, b


# ------------------------------------------------------------------ totals
TOTAL = [  # (weight, pattern): higher means more certainly the payable total
    (5, r"\btotal (?:payable|invoice) (?:amount|value)?.*|\bamount (?:due|payable)\b.*|\bbalance due\b.*|\btotal (?:amount )?due\b.*"
        r"|\binvoice total\b.*|\bgrand total\b.*|\btotal payable\b.*|\bnet payable\b.*|\bpayable amount\b.*"
        r"|\btotal amount incl.*|^(?:final|round) (?:total|amount|bill)\b.*|^final\b\W*(?:rs\.?|inr)?\W*$|\bnet amt\b.*|\bamount to (?:be paid|pay)\b.*|\bkul (?:rakam|raqam|yog|jod|rashi|total)\b.*|कुल राशि|कुल योग"),
    (4, r"\btotal (?:in |to pay )?(?:gbp|eur|usd|inr|pln|cost|value|amount|gross|to pay)\b.*|\bgross (?:amount|total)\b|\btotal inc.*|\b(?:invoice|bill) (?:amount|total|value)\b.*|^(?:amount|amt|sum|value|price) (?:incl\w*\.?|after|with) (?:tax|gst|vat)\b.*|^(?:you |please |to )pay\b(?! by| before| on).*"),
    (3, r"^nett? total\b.*|^total\b(?!.*(?:vat|tax|net|ex\b|goods|hours|qty|quantity|excl|fees|before)).*|^(?:jod|kul)\b.*|टोटल|कुल|एकूण|योग"),
]
SUBTOTAL = (r"\bsub\s*-?\s*total\b|\btotal (?:net|nett|goods|ex)\b.*|\bnett?\b(?: amount| total| value)?.*|\bcost nett\b"
            r"|\btaxable (?:amount|value|goods)\b|^goods\b|\btotal excl.*|\btotal - ex.*|\btotals:?$|\b(?:amount|total|value) \(?before (?:tax|vat|gst)\b|\btotal (?:fees|taxable)\b|\b(?:basic|assessable) (?:amount|value|total)\b|^jod\b|उप\s*योग")
TAX = (r"\btotal (?:vat|taxe?s?|gst)\b.*|\b(?:vat|tax|gst|hst|tva|iva|mwst|ust)\s*(?:total|amount|payable)?\b\s*(?:\(?@?\s*(?:at )?\s*[\d.,]+\s*%\)?)?.*"
       r"|\btax payable\b")
TAX = rf"^(?!.*(?:(?:before|excl\w*\.?|after|incl\w*\.?|ex) (?:tax|vat|gst)\b|tax invoice|\breg|number|\bno\b)).*?(?:{TAX})"


GST = {"cgst": r"\bcgst(?:\b|(?=\d))|\bcent(?:ral|\.)? ?(?:tax|gst)\b", "sgst": r"\b(?:sgst|utgst)(?:\b|(?=\d))|\b(?:state|ut) (?:tax|gst)\b", "igst": r"\bigst(?:\b|(?=\d))|\bintegrated (?:tax|gst)\b", "cess": r"\bcess\b", "tcs": r"\btcs\b"}


def _amounts_near(rows, seg: Seg, m: re.Match):
    """Amounts belonging to a label: the end of its own segment, the rest of its row, or just below."""
    tail = DATE.sub(" ", seg.text[m.start():])
    for t in reversed(re.findall(r"(?:[£€₹$]\s*)?-?\d[\d.,]*\d|\d", tail)):
        if re.search(rf"{re.escape(t)}\s*%", tail):
            continue
        if re.search(r"[.,]\d\d$", t) or t[0] in "£€₹$" or re.fullmatch(r"\d{2,7}", t) and seg.text.rstrip("/- ").endswith(t):
            v = amount(t)
            if v is not None:
                yield 0.0, v, seg
                break
    for s in reversed([s for s in rows[seg.row] if s.x0 > seg.x1 - 1]):
        v = amount(re.sub(r"^[A-Z]{3}\s+", "", s.text))
        if v is not None and "%" not in s.text:
            yield 0.3, v, s
            break
    k = 0
    for r in rows[seg.row + 1:seg.row + 5]:
        if r[0].page != seg.page:
            break
        for s in r:
            if min(s.x1, seg.x1 + 25) - max(s.x0, seg.x0 - 25) > 0:
                v = amount(s.text)
                if v is not None:
                    yield 1.0 + k, v, s
                k += 1
                break


def _label_amounts(rows, pattern, weight=1.0, heading=()):
    rx, out = re.compile(pattern, I), []
    for row in (r for r in rows if r[0].row not in heading):
        for seg in row:
            m = rx.search(seg.text)
            if not m or len(seg.text) > 90 or re.search(r"\w/\d|\b(?:by|on|before|date|dt)\b\W*$", DATE.sub("", seg.text), I):                 # "GST/0421/26" is the number of a bill, "Net due by" asks for a date
                continue
            for d, v, s in _amounts_near(rows, seg, m):
                out.append((weight - d * 0.8 + seg.row / 2000, v, s))
    return out


def _totals(rows, h, conf, notes, pages_skipped: bool, heading=()):
    """heading: row numbers of the table heading. "Total" there is a column."""
    totals = [c for w, p in TOTAL for c in _label_amounts(rows, p, w, heading)]
    subs = _label_amounts(rows, SUBTOTAL, 3, heading)
    taxes = _label_amounts(rows, TAX, 3, heading)
    taxes = [t for t in taxes if not re.search(r"reg|number|\bno\b", t[2].text, I)]
    # GST parts, printed separately
    parts = {}
    for k in ("cgst", "sgst", "igst", "cess", "tcs"):
        c = [x for x in _label_amounts(rows, GST[k], 1) if x[1] >= 0 and x[0] > 0]       # beside or right below: an empty IGST line takes nothing
        if c:
            inside = lambda s: bool(re.search(rf"\S.*(?:{GST[k]})", re.sub(r"^\W*(?:add|output)\b\W*", "", s.text, flags=I), I))         # "HSN 9989 Taxable 100.00 IGST 18% 18.00": one line of a tax summary
            parts[k] = max(c, key=lambda t: t[0] - 0.5 * inside(t[2]))[1]
    if parts:
        for k, v in parts.items():
            h[f"{k}_amount"] = v
        taxes.append((5, round(sum(v for k, v in parts.items() if k != "tcs"), 2), rows[0][0]))
    # "IGST @ 5%" and "IGST @ 12%" on two lines: their sum is a candidate as well.
    rated = {}
    for s in (s for r in rows for s in r):
        if (m := re.search(r"\b([csi]gst|utgst|(?:central|state|integrated) (?:tax|gst)|vat|gst|tax|hst|tva|iva)\b[^\d%]{0,12}(\d\d?(?:\.\d+)?)\s*%", s.text, I)) and (near := next(_amounts_near(rows, s, m), None)):
            rated.setdefault((m[1].lower(), float(m[2])), near[1])
    if len(rated) > len({k for k, _ in rated}):
        taxes.append((3, round(sum(rated.values()), 2), rows[0][0]))
    c = _label_amounts(rows, r"\bround(?:ed|ing)?\s*(?:off)?\b|\br/o\b", 1)
    round_off = c[0][1] if c and abs(c[0][1]) < 1 else 0.0

    # Every printed money value is a candidate too; arithmetic decides which three belong together.
    money = {}
    for row in rows:
        for s in row:
            m = re.search(r"(?:^|[:=\s])((?:[£€₹$]\s?)?[\d.,]*\d(?:[.,]\d\d\D{0,3}|\s?/-))$", s.text)          # "Before tax: Rs 48,900.00" and "9529/-" as well
            if m and (v := amount(m[1])) is not None and v > 0 or re.search(r"[.,]\d\d\D*$", s.text) and (v := amount(re.sub(r"^[A-Z]{3}\s+", "", s.text))) is not None and v > 0:
                money[v] = s
    best_score = {}
    for name, cands in (("t", totals), ("s", subs), ("x", taxes)):
        best_score[name] = {}
        for sc, v, s in cands:
            if v >= 0 and sc > best_score[name].get(v, (-9, None))[0]:
                best_score[name][v] = (sc, s)
    T, S_, X = best_score["t"], best_score["s"], best_score["x"]
    extra = [v for _, v in adjustments("\n".join("  ".join(s.text for s in r) for r in rows))]
    if extra and not any(X):                   # "Gross amount", "Discount", "Net amount": what is left after it is the total
        T |= {v: (4.5, s) for v, (sc, s) in S_.items() if any(abs(u + e - v) < 0.011 for u in (*T, *S_) for e in (*extra, sum(extra)))}
    if not T and S_ and not any(X) and not pages_skipped:            # "Net amount 91,048" and nothing after it
        T = {v: (min(sc, 3), s) for v, (sc, s) in S_.items()}
    for v, (sc, s) in [*T.items(), *S_.items()] if extra else ():       # the taxable value after a discount or freight is not always printed
        for e in {*extra, sum(extra)}:
            S_.setdefault(round(v + e, 2), (min(sc, 3) - 0.5, s))
    none = (0, None)
    best = None
    pool_t = {**{v: none for v in money}, **T}
    pool_s = {**{v: none for v in money}, **S_}
    if len(pool_t) * len(pool_s) < 60000:
        for t, (st, segt) in pool_t.items():
            if t <= 0:
                continue
            for s, (ss, segs) in pool_s.items():
                x = round(t - s - round_off, 2)
                if s <= 0 or x <= 0 or x > 0.45 * s:
                    continue
                hit = next((v for v in (x, round(x - 0.01, 2), round(x + 0.01, 2)) if v in X or v in money), None)
                if hit is None and parts and not round_off and t == int(t):         # rounded to whole rupees, and the round off itself is unreadable
                    hit = next((v for v in X if 0 < abs(x - v) <= 0.5), None)
                if hit is None:
                    continue
                rate = 100 * hit / s
                usual = min(abs(rate - r) for r in (5, 6, 12, 18, 20, 28, 23, 19, 21, 22, 10)) < 0.06
                if not usual and X.get(hit, none)[0] < 2.4:
                    continue
                score = st + ss + X.get(hit, none)[0] + (1.5 if usual else 0) + 0.4 * (t in T) * (s in S_)
                if (st > 0) + (ss > 0) + (hit in X) < 2 and not (st >= 3 or usual and st + ss + X.get(hit, none)[0] > 2):
                    continue
                if best is None or score > best[0] + 1e-6 or abs(score - best[0]) < 1e-6 and t > best[1]:
                    best = (score, t, s, hit)
    top = max(T.items(), key=lambda kv: (kv[1][0], kv[0]), default=None)
    if best and not (top and top[1][0] >= 4.9 and best[1] not in T and top[0] > best[1]):
        _, h["total_amount"], h["subtotal"], h["tax_amount"] = best
        round_off = round_off or (gap if abs(gap := round(best[1] - best[2] - best[3], 2)) > 0.01 else 0)
        ok = min((x[1].conf for x in (T.get(best[1]), S_.get(best[2]), X.get(best[3])) if x and x[1]), default=0.9)
        conf["total_amount"] = conf["subtotal"] = conf["tax_amount"] = min(0.99, 0.97 * ok + 0.02)
        h["tax_percent"] = round(100 * best[3] / best[2], 1 if abs(round(100 * best[3] / best[2]) - 100 * best[3] / best[2]) > .06 else 0)
    elif top and top[0] >= 0:
        h["total_amount"] = top[0]
        conf["total_amount"] = (0.9 if top[1][0] >= 3.9 else 0.8) * top[1][1].conf
        zero_tax = [v for v in X if v == 0]
        same = [v for v in S_ if abs(v + round_off - top[0]) < 0.011]
        if same or zero_tax or not X:
            h["subtotal"], h["tax_amount"] = round(top[0] - round_off, 2), 0.0
            conf["subtotal"] = conf["tax_amount"] = 0.85 if same or zero_tax else 0.6
        elif S_:
            h["subtotal"] = max(S_.items(), key=lambda kv: kv[1][0])[0]
            conf["subtotal"] = 0.5
            tx = max(X.items(), key=lambda kv: kv[1][0])[0]
            h["tax_amount"], conf["tax_amount"] = tx, 0.5
    if round_off:
        h["round_off"] = round_off


# ------------------------------------------------------------------ parties
SUFFIX = re.compile(r"\b(?:ltd|limited|plc|llp|llc|inc|gmbh|pvt|corp|s\.?r\.?l|s\.?p\.?a|sp\. ?z ?o\.? ?o|a/s|b\.?v|n\.?v|s\.?a\.?s?"
                    r"|enterprises?|industries|traders?|stores?|medical|stationery|services|transport|agency|agencies|print|logistics"
                    r"|solutions|engineering|electricals?|packaging|works)\b\.?"
                    r"|ट्रेडर्स|स्टोर्स?|एंटरप्राइज\S*|एजेंसी|भंडार|ब्रदर्स|इंडस्ट्रीज|स्टेशनरी|मेडिकल|लिमिटेड|ट्रांसपोर्ट|दुकान", I)
WEAKLY = r"^(?:patient|guest|student) (?!name|id\b|no\b|care|reg|house|details)(?=[a-z]+ [a-z]+$)|^(?:patient|guest|student|parent|member|company|consignor|(?:kind )?attn|attention)\b\.?(?:'?s)?(?: (?:name|details))?\s*(?::|$)"         # a customer only when nobody is named more clearly
_WHO = r"(?:customer|cust\b\.?|client|buyer|purchaser|party|payer|recipient|receiver|consignee)(?:'?s)?"
_MORE = r"(?:\s*(?:names?|details?|particulars|info\w*|address|m/s\.?|&|and|/|\([^()]{2,20}\)))*"
CUSTOMER = (rf"\bbuyer\s*\(bill(?:ed)?[ -]*to\)\s*:?|\b(?:invoice[ds]?|bill(?:ed|ing)?|sold|charged?|issued|supplied)(?: ?(?:&|and|/) ?ship(?:ped)?)?[ -]*to\b(?: address\b)?\s*(?:\((?:buyer|customer|party)\)|party|customer|m/s\.?)?\)?\s*[:,]?"
            rf"|^(?:prepared|invoiced?|bill(?:ed)?) for\s*(?::|$)|^\s*(?:\w+ ?/ ?)?{_WHO}(?:\s*(?:/|&|and)\s*{_WHO})*{_MORE}\s*(?::-?|-|$)\s*|\b(?:customer|cust\.?|client|buyer|party)(?:'?s)? (?:name|particulars|details(?=\s+[A-Z]))(?:\s*(?:&|and|/)\s*address)?\s*:?"
            rf"|^(?:name|details?|address)(?:\s*(?:&|and|/)\s*(?:name|address|details?))?\s+of\s+(?:the\s+)?{_WHO}{_MORE}\s*:?|^messrs\b\.?\s*:?|^(?:grahak|kharidar|party)(?: ka)?(?: naam)?\s*[:\-]?\s*(?:$|(?<=[:\- ])(?=[A-Z]))"
            rf"|{WEAKLY}|^to\s+(?!be\b|the\b)(?=[A-Z][a-z]+\.? [A-Z])|^billing (?:address|details)\s*:?|^to\s*[:,]?\s*$|^to\s*[:,]|\bm/s\.?|\binvoice address\s*:?|सर्वश्री|^श्री(?:मती)?\s+(?=\S)|^name\s*(?::|$)|(?:ग्राहक|क्रेता|खरीदार)(?:\s*का)?(?:\s*नाम)?\s*:?")
SELLER = r"(?:sold|supplied|issued|billed) by|(?:seller|vendor|supplier)(?: name| details)?"
LETTERS = re.compile(r"[A-Za-z]{3}|[\u0900-\u097f]{3}")
JUNK = re.compile(r"^\W*(?:\w+ )?bill\W*$|\bdue (?:on|by|before|date|dt)\b|\bpaid by\b|\bpay this by\b|^tax point\b|\bpay(?:able)? (?:on|by|before)\b|bill of supply|हस्ताक्षर|signature|\bbill no\b|बिल|बीजक|चालान|दिनांक|तारीख|कुल|राशि|विवरण|invoice|statement|page \d|\btel\b|phone|e-?mail|www\.|@|\bdate\b|\bvat\b|\bgst|registered|company (?:reg|no)|terms|"
                  r"payment|\bbank\b|sort code|account|cheque|\btotal\b|credit memo|cash memo|authori[sz]ed|received|\bfor\b|subject to|"
                  r"order|quantity|description|registration|conditions|insurance|delivery|debt|assigned", I)
TRADE = re.compile(r"\b(?:contractors?|dealers?|suppliers?|manufacturers?|specialists?|importers?|exporters?|stockists?|wholesalers?|agents?|merchants?|repairing|rewinding|orders accepted)\b|विक्रेता|थोक|शुद्ध", I)
POSTCODE = re.compile(r"\b[A-Z]{1,2}\d[A-Z\d]? ?\d[A-Z]{2}\b|\b[1-9]\d{2} ?\d{3}\b|\b\d{5}\b|\b\d\d-\d{3}\b")


LEGAL = re.compile(r"\b(?:ltd|limited|plc|llp|gmbh|inc|llc|a/s|pvt|s\.?r\.?l|sp\. ?z)\b", I)
STATES = {code: (short, name) for code, short, name in (s.split(" ", 2) for s in (
    "01 JK Jammu and Kashmir|02 HP Himachal Pradesh|03 PB Punjab|04 CH Chandigarh|05 UK Uttarakhand|06 HR Haryana|07 DL Delhi|08 RJ Rajasthan|"
    "09 UP Uttar Pradesh|10 BR Bihar|11 SK Sikkim|12 AR Arunachal Pradesh|13 NL Nagaland|14 MN Manipur|15 MZ Mizoram|16 TR Tripura|"
    "17 ML Meghalaya|18 AS Assam|19 WB West Bengal|20 JH Jharkhand|21 OD Odisha|22 CG Chhattisgarh|23 MP Madhya Pradesh|24 GJ Gujarat|"
    "26 DN Dadra and Nagar Haveli and Daman and Diu|27 MH Maharashtra|29 KA Karnataka|30 GA Goa|31 LD Lakshadweep|32 KL Kerala|33 TN Tamil Nadu|"
    "34 PY Puducherry|35 AN Andaman and Nicobar Islands|36 TS Telangana|37 AP Andhra Pradesh|38 LA Ladakh|96 FC Foreign Country").split("|"))}
REGION = re.compile(rf"(?:(?:state\s*:\s*)?\b(?:{'|'.join(n for _, n in STATES.values())}|India|U\.?K\.?|United Kingdom|England|Scotland|Wales|USA?|UAE)\b[\s,.()\-\d]*)+", I)     # a line that only says which state or country


def _junk(t: str, labelled=False):
    """Not a name. In a company's registered name words like "insurance" or "delivery" are fine, and "bank" too when a label says whose name it is."""
    if LEGAL.search(t):
        t = re.sub(rf"\b(?:insurance|delivery|orders?|payments?|debt{'|bank' if labelled else ''})\b", "", t, flags=I)
    return JUNK.search(t)


def _split_name(t: str) -> tuple[str, str]:
    """"Acme Works, 12 Mill Road, Leeds LS1 4AP": the name and the address on one line."""
    name, _, rest = t.partition(",")
    return (name.strip(), rest.strip(" ,.")) if len(name) > 3 and LETTERS.search(name) and not re.search(r"\d", name) and POSTCODE.search(rest) and _is_address(rest) else (t, "")


def _norm(s):
    return re.sub(r"[^a-z0-9\u0900-\u097f]", "", re.sub(r"\b(?:limited|ltd|uk|u\.k)\b\.?", "", s.lower()))


def is_own(name: str) -> bool:
    n = _norm(name)
    return any(_norm(o) and _norm(o) in n for o in settings.own_names)


def _clean_name(t: str) -> str:
    t = re.sub(r"^(?:from|(?:sold|supplied|issued) by|vendor|seller|supplier|issuer|shipper|for|to|m/s\.?|name|(?:bank )?(?:account|a/c) name|service provider|customer(?: name)?)\s*[:.]?\s+", "", t.strip(), flags=I)
    t = re.sub(r"\s*(?:,?\s*\b(?:registered\b|registration\b|company reg|vat\b|tel\b|unit \d).*)$", "", t, flags=I)
    m = re.search(r"\b(?:payable to|property of|behalf of)\s+(.{4,60}?(?:ltd|limited|plc|llp)\b)", t, I)
    if m:
        t = m[1]
    t = re.sub(r"\bPut(?=\.? (?:ltd|limited)\b)", "Pvt", t, flags=I)            # a handwritten v
    t = re.sub(r"\bP[Iil1]c\b", "Plc", re.sub(r"[+|■•*~]+", " ", t))
    return re.sub(r"\s+", " ", t).strip(" ,:;-.") + ("." if re.search(r"\bo\.o\.$", t) else "")


def _street(text: str) -> str:
    """One address line without a label or a phone number that shares the line."""
    text = re.sub(r"^(?:.*\bregistered office\s*:|(?:trading |head office )?address\b\s*:?|पता(?=\s)\s*:?)\s*", "", text, flags=I)
    return re.sub(r"[\s,]+(?:fax|tel|phone|e-?mail|vat|eori|gstin|p\.? ?iva)\b.*$", "", text.replace(" · ", ", "), flags=I).strip(" ,*")


def _address(rows, seg: Seg, name: str) -> str | None:
    """Lines straight below (or after) a name that share its left edge or centre."""
    i = seg.text.lower().find(name.lower()[-8:]) if name else -1
    tail = seg.text[i + 8:].strip(" ,.-") if i >= 0 else ""
    lead = 14 + (4 * seg.h if re.match(r"\s*(?:(?:to|from)\s*[:,]|m/s\b)", seg.text, I) else 0)       # "To: Name": the lines below start under the name
    under = seg.x0 + max(seg.text.lower().find(name.lower()[:8]), 0) * (seg.x1 - seg.x0) / max(len(seg.text), 1)
    if POSTCODE.search(tail) and _is_address(tail) and len(tail) < 160:                  # all of it on the line of the name
        return _street(tail)
    out, last = [_street(tail)] if len(tail) > 5 and re.match(r"(?:unit|plot|suite|no)?s?\b.{0,4}\d", tail, I) else [], seg
    said = False                               # "Address ..." in a bill book: whatever follows is one
    for r in rows[seg.row + 1:seg.row + 17]:
        if r[0].page != seg.page or r[0].y0 - last.y1 > 1.9 * max(last.h, 7):
            break
        s = next((s for s in r if -14 < s.x0 - seg.x0 < lead or abs(s.x0 - under) < 16 or abs((s.x0 + s.x1) - (seg.x0 + seg.x1)) < 24 or abs(s.x1 - seg.x1) < 8
                  or out and abs(s.x0 - last.x0) < 3), None)
        if s is None:
            continue
        if re.fullmatch(r"[-_=*. ]{8,}", s.text):              # a line drawn with characters
            break
        if re.search(r"\bgst|^state\b|\b(?:no|num|date|dt|id)\b\.?\s*:?$|#\s*:?$|\binv\b|^(?:बिल|दिनांक|ग्राहक|क्रमांक|मो)|\b(?:iban|bic|swift|ifsc|trn|ein|eori|gstin|p\.? ?iva|tel|phone|mob|fax|e-?mail|vat|tax|pan|invoice|date|www|drug|reg|krs|bdo|sort code|account|a/c|bank|number|commercial)\b|^\d{1,2}[.)]\s|^(?:item|particulars)$|^(?:\w+ )?(?:bill|receipt|cash memo)$|@|:$|^[TFEW]\s*:|^(?!(?:address|shop|plot|flat|house|unit|at|add|village|post|po|dist|district|tal|taluka|city|town|pin)\b)[a-z][\w .#/()'-]{1,28}\s?:\s*\S", s.text, I):
            if out:
                break
            last = s
            continue
        if out and (r[-1] is not s and re.match(r"\s*:", r[r.index(s) + 1].text) or re.match(r"(?!add|city|town|dist|taluk|pin|post|near|opp|at\b|landmark|country)[A-Za-z][^\d:,]{2,24}\s?:\s*\S", s.text, I)):            # "Bill ref   : 98": the next labels, not the address
            break
        last, said = s, said or bool(re.match(r"address\b|पता\s", s.text, I))
        if re.fullmatch(r"(?:limited|ltd|plc|llp|llc|inc|gmbh)\.?", s.text.strip(), I) or not out and not re.search(r"\d", s.text) and TRADE.search(s.text):
            continue
        out.append(_street(s.text))
        if POSTCODE.search(s.text) and len(out) > 1 or len(out) >= 8:
            below = rows[s.row + 1] if s.row + 1 < len(rows) and rows[s.row + 1][0].page == s.page and rows[s.row + 1][0].y0 - s.y1 < 1.2 * max(s.h, 7) else []
            out += [_street(q.text) for q in [*r[r.index(s) + 1:r.index(s) + 2], *(q for q in below if abs(q.x0 - s.x0) < 8)] if REGION.fullmatch(q.text.strip()) and not re.match(r"state", q.text, I)][:1]
            break
    text = re.sub(r"(?<=[A-Za-z]), (\d{1,4})(?=,|$)", r" \1", ", ".join(out))              # "Suite" / "900"
    return text if len(text) > 8 and (said or _is_address(text)) else None


def _is_address(text: str) -> bool:
    """A number or a street word, at least two words, and nothing that belongs to other kinds of lines."""
    return bool(re.search(r"\d|\b(?:road|street|lane|avenue|near|opp|nagar|chowk|marg|colony|bazaa?r|market)\b|रोड|नगर|चौक|बाज़?ार|कॉलोनी|टाउन|गली", text, I) and len(re.findall(r"[^\W\d_]{4,}|[\u0900-\u097f]{3,}", text)) >= 2 and not find_date(text) and not re.search(r"\d[.,]\d\d(?!\d)", text)
                and not re.search(r"\bdue\b|\bdays\b|thank you|cheques?\b|registered in\b|subject to|jurisdiction|disclaimer|conditions|cust\. code|\b[A-Z]{2}\d\d ?[A-Z]{4} ?\d{4}", text, I))


def _same_place(a: str, b: str) -> bool:
    """Same postcode and mostly the same words. An Indian PIN code alone covers a whole district."""
    codes, words = zip(*(({re.sub(r"\s", "", m[0]) for m in POSTCODE.finditer(t)}, set(re.findall(r"[^\W\d_]{4,}", REGION.sub(" ", t).lower()))) for t in (a, b)))
    return bool(codes[0] & codes[1]) and 2 * len(words[0] & words[1]) > min(len(words[0]), len(words[1]))


def _address_elsewhere(rows, mine) -> str | None:
    """No address under the name: a "Registered Office:" line, or a letterhead block that ends in a postcode."""
    top = [r for r in rows if r[0].page == rows[0][0].page]
    registered = None
    for row in top[:len(top) // 2]:
        for seg in row:
            if not POSTCODE.search(seg.text) or find_date(seg.text) or not mine(seg.text):
                continue
            block, last = [seg], seg
            for r in reversed(top[max(0, seg.row - 8):seg.row]):
                s = next((s for s in r if abs(s.x0 - seg.x0) < 4 or abs(s.x1 - seg.x1) < 3), None)
                if s and last.y0 - s.y1 > 1.2 * max(seg.h, 7):
                    break
                if s:
                    block.insert(0, s)
                    last = s
            label = next((i for i, s in enumerate(block) if re.search(r"\b(?:site|ship|deliver\w*|bill|invoice|customer|bank|to)\b", s.text, I)), None)
            text = ", ".join(_street(s.text) for s in block if not SUFFIX.search(s.text))
            if label is None and len(block) > 1 and mine(text) and _is_address(text):
                if not re.match(r"registered", block[0].text, I):
                    return text
                registered = registered or text              # only if no trading address is printed
    if registered:
        return registered
    for row in rows:
        for seg in row:
            m = re.search(r"\b(?:registered office|trading address|head office)\s*[:\-–]*\s*(.+)", seg.text, I)
            if m and (c := POSTCODE.search(m[1])) and mine(m[1]):
                return m[1][:c.end()].strip(" ,.")
    for seg in (s for r in top[-max(6, len(top) // 6):] + top[:5] for s in r):         # "Street, Town 450331" alone at the foot or the head of the page
        if POSTCODE.search(seg.text) and "," in seg.text and len(seg.text) < 120 and mine(seg.text) and _is_address(seg.text) and not JUNK.search(seg.text):
            return seg.text.strip(" ,")
    return None


LABEL = re.compile(r"\s*([^\W\d][^\d:,]{2,28}?)\s*(?::[\s-]*|$)")


def _labelled_blocks(rows, body: float):
    """(name, seg) of every name with an address below it and some label before, left of or above it, whatever the label says. Sellers print none."""
    out = []
    for seg in (s for r in rows for s in r if s.h < 1.25 * body):
        label, name = "", seg.text
        if (m := LABEL.match(name)) and m.end() < len(name):
            label, name = m[1], name[m.end():]
        name = _clean_name(name)
        if re.match(r"\s*:", next((s.text for s in rows[seg.row] if s.x0 > seg.x1), "")):          # "Order ref   : 4589": a label with its value
            continue
        if len(name) < 4 or not LETTERS.search(name) or re.search(r"\d|:\s*$|\b(?:no|id|num|number|date)\W*$", seg.text if not label else name, I) or _is_address(name) or _junk(name, True) or REGION.fullmatch(name) or not (a := _address(rows, seg, name)) or not POSTCODE.search(a):
            continue
        if not re.search(r"\d", a.split(",")[0] + a.split(",")[-1] if a.count(",") else a) and not _is_address(a):
            continue
        if any(LETTERS.search(s.text) and not _is_address(s.text) and not re.search(r"\d", s.text) for r in rows[seg.row + 1:seg.row + 2] for s in r if abs(s.x0 - seg.x0) < 6 and _norm(s.text)[:12] in _norm(a) and not re.search(r",|\b(?:road|street|lane|house|estate|building|park|bazaa?r|nagar|peth)\b", s.text, I)):
            continue                           # what follows is another name: this line is the label itself
        if not label:
            near = [s for s in rows[seg.row] if s.x1 <= seg.x0 and seg.x0 - s.x1 < 90][-1:] + [s for r in rows[max(0, seg.row - 1):seg.row] for s in r if s.page == seg.page and abs(s.x0 - seg.x0) < 6 and seg.y0 - s.y1 < 1.5 * seg.h]
            label = next((m[1] for s in near if s.h < 1.25 * body and (m := LABEL.fullmatch(s.text))), "")
        if label and len(label.split()) < 5 and not SUFFIX.search(label) and not _is_address(label) and not re.search(rf"{SHIP_TO}|{SELLER}|\bfrom\b|remit|pay|\b(?:tax|gst|retail)? ?invoice$|^bill$|memo$|supply$|registered|office|branch|bank|works|\bat\b|\b(?:no|id|num|number|date|mode|payment|transport|salesman)\W*$", label, I):
            out.append((name, seg))
    return out


def _parties(rows, h, conf, table=(), start=0):
    """start: the row of the table heading. table: row numbers of the item table. Names in there are products or shippers, hardly ever the vendor."""
    above = rows[:start or None]              # an address never runs on into the item table
    address = lambda s, name: _address(above if s.row < len(above) else rows, s, name)
    customer_segs = []
    c = []
    rx = re.compile(CUSTOMER, I)
    for row in rows:
        for seg in row:
            m = rx.search(seg.text)
            if not m or len(seg.text) > 110:
                continue
            if re.match(r"to\b", m[0], I) and any(re.search(r"payment advice|remittance", s.text, I) for q in rows[max(0, seg.row - 6):seg.row] for s in q):
                continue                              # the tear-off slip goes back to the vendor
            if re.match(r"to\b", m[0], I) and any(re.match(r"from\b", s.text, I) and abs(s.x0 - seg.x0) < 14 for q in rows[max(0, seg.row - 2):seg.row + 1] for s in q):
                continue                              # FROM one town, TO another: a route
            if re.match(r"name|company|श्री", m[0], I) and (seg.row >= start or seg.row < 2 or SUFFIX.search(seg.text) and seg.row < 3):
                continue                              # a bank account's name, or a shop called "Shri ..."
            weak = 100 * bool(re.match(rf"billing|{WEAKLY}", m[0], I))       # some sellers print their own "Billing address" beside "Bill to"
            rest = _clean_name(seg.text[m.end():])
            if len(rest) > 3 and LETTERS.search(rest) and not _junk(rest, True):
                c.append((weak, rest, seg))
                continue
            for d, s in sorted(_neighbours(rows, seg, 3), key=lambda n: n[0]):       # nearest first: right below beats a far column on the right
                t = _clean_name(s.text)
                if len(t) > 3 and LETTERS.search(t) and not _junk(t, True) and not rx.search(s.text) and not re.search(SHIP_TO, s.text, I):
                    c.append((weak + d + 0.5, t, s))
                    break
    if not c:
        heights = sorted(s.h for r in rows for s in r) or [10]
        c = [(20, name, seg) for name, seg in _labelled_blocks([r for r in above if r[0].page == rows[0][0].page], heights[len(heights) // 2] or 10)]
    own = [(s, _clean_name(s.text)) for r in rows for s in r if is_own(s.text) and len(s.text) < 60]
    if own:
        seg, name = max(own, key=lambda o: (bool(SUFFIX.search(o[1])), -o[0].row))
        m = next((x for x in settings.own_names if x), "")
        i = re.search(r"\s*".join(map(re.escape, m.replace(" ", ""))), name, I)
        name = name[i.start():].strip() if i else name
        h["customer_name"], conf["customer_name"] = name, 0.95 * seg.conf
        customer_segs = [s for s, _ in own]
        h["customer_address"] = next((a for s, _ in own if (a := address(s, name))), None)
    elif c:
        _, name, seg = min(c, key=lambda t: (t[0] >= 100, not SUFFIX.search(t[1]), t[0]))
        name, beside = _split_name(name)
        h["customer_name"], conf["customer_name"] = name, (0.9 if SUFFIX.search(name) else 0.7) * seg.conf
        h["customer_address"] = beside or address(seg, name)
        customer_segs = [seg]

    if h.get("customer_name") and not h.get("customer_address"):          # the address has a label of its own
        labels = [s for r in above for s in r if re.fullmatch(r"(?:customer|client|buyer|party|billing|bill to|invoice)(?:'?s)? address\s*:?", s.text.strip(), I)]
        h["customer_address"] = next((a for s in labels if (a := address(s, ""))), None)

    text = " ".join(s.text for r in rows for s in r)
    domains = {_norm(d) for d in re.findall(r"(?:@|www\.)([\w-]{4,})\.", text)} - {"gmail", "yahoo", "outlook", "hotmail"}
    cust = _norm(h.get("customer_name") or "") or "\0"
    scores: dict[str, list] = {}
    last_row = max(len(rows), 1)
    first_page = rows[0][0].page if rows else 1
    sellers = []                              # the name right after or below a "Sold by" label
    for seg in (s for r in rows if r[0].row not in table for s in r if re.fullmatch(rf"(?:{SELLER}|from)\s*[:.]?", s.text.strip(), I)):
        near = [(d, s) for d, s in _neighbours(rows, seg, 1) if LETTERS.search(s.text) and not _junk(s.text) and not rx.search(s.text) and (len(seg.text) > 6 or SUFFIX.search(s.text) or address(s, s.text))]          # "From" also starts a route
        sellers += [min(near, key=lambda n: n[0])[1]] if near else []
    # "For Acme Works" above the signature: who signs the bill is who sells.
    signs = {_norm(_clean_name(s.text)) for r in rows[max(table) + 1 if table else last_row // 2:] for s in r if re.match(r"[Ff](?:or|OR)\b\W*[A-Z]", s.text)}
    heights = sorted(s.h for r in rows for s in r) or [10]
    body = heights[len(heights) // 2] or 10
    for row in (r for r in rows if r[0].row not in table):
        for seg in row:
            t = _clean_name(seg.text)
            sfx = SUFFIX.search(t)
            if sfx and len(t) > 45:
                t = _clean_name(t[:sfx.end()] if sfx.start() > 4 else t)
            if not 4 <= len(t) <= 70 or rx.fullmatch(seg.text.strip()) or is_own(t) or not LETTERS.search(t) or re.match(r"^\W*\d", t):
                continue
            n = _norm(t)
            if len(n) < 4 or cust in n or n in cust or cust[:10] in n and rx.search(seg.text):
                continue
            strong = re.search(r"payable to|property of|^(?:from|(?:sold|supplied|issued) by|vendor|seller|supplier|issuer|for|(?:bank )?(?:account|a/c) name|name)\b\s*:?", seg.text.strip(), I)
            if _junk(t) and not (strong and sfx):
                continue
            below = next((s for r in rows[seg.row + 1:seg.row + 3] for s in r if abs(s.x0 - seg.x0) < 6 and s.y0 - seg.y1 < seg.h
                          and re.fullmatch(r"(?:limited|ltd\.?|plc|llp)", s.text.strip(), I)), None)
            if below and not re.search(r"\b(?:ltd|limited|plc|llp)\b", t, I):        # "Acme Office Supplies" / "Limited"
                t += " " + below.text.strip()
                n = _norm(t)
            above_it = next((s for r in rows[max(0, seg.row - 2):seg.row] for s in r if s.page == seg.page and abs(s.x0 - seg.x0) < 3 and abs(s.h - seg.h) < 0.5
                             and seg.y0 - s.y1 < 0.6 * seg.h and seg.h > 1.3 * body), None) if sfx else None
            if above_it and LETTERS.search(above_it.text) and not JUNK.search(above_it.text) and not SUFFIX.search(above_it.text):       # one big heading over two lines
                t = f"{above_it.text.strip()} {t}"
                n = _norm(t)
            if not strong and ((m := re.match(r"[^\d:]{2,25}\s?:\s*(\S.*)", seg.text)) and not SUFFIX.search(m[1]) or not _norm(SUFFIX.sub("", t)) or not sfx and (POSTCODE.search(t) or re.search(r"\d|,", t) and _is_address(t))):
                continue                              # "Transport: By road", "Transport", "Shop 4, Mill Road": a label or an address, no name
            legal = LEGAL.search(t)
            score = 3.5 * bool(legal) + 1.6 * bool(sfx and not legal) + 1.5 * bool(strong) + 5 * (seg in sellers) + 2 * (n in signs)
            if seg.page == first_page:
                score += 1.2 * (1 - seg.row / last_row)
                score += min(1.6, max(0, seg.h / body - 1.15) * 1.6)      # big print at the top is the letterhead
            if seg.page == first_page and seg.row < 3 and address(seg, t):      # first thing on the page, with an address below: the letterhead
                score += 0.3
            if any(len(d) > 3 and (d[:6] in n or n[:6] in d) for d in domains):
                score += 2.0
            if re.search(r"\bbank\b|finance|factor", t, I):
                score -= 3
            k = scores.setdefault(n, [0.0, t, seg, 0])
            k[3] += 1
            if score > k[0]:
                k[0], k[1], k[2] = score, t, seg
    ranked = sorted(scores.values(), key=lambda k: -(k[0] + 0.7 * min(k[3] - 1, 3)))
    if ranked and ranked[0][0] > 1.2:
        sc, name, seg, n = ranked[0]
        if seg.page != first_page and not any(_norm(_clean_name(s.text)) == _norm(name) for r in rows if r[0].page == first_page for s in r):  # an attachment's shorter name: prefer the fuller one on the invoice itself
            sc, name, seg, n = next((k for k in ranked if k[2].page == first_page and _norm(name)[:12] in _norm(k[1])), ranked[0])
        # A logo stacked in two lines, "ACME" over "TOOLS": the web domain tells which words belong together.
        if d := next((d for d in domains if _norm(name) in d and _norm(name) != d), None):
            for t in (s.text for r in rows for s in r):
                if _norm(t) and d in (_norm(t) + _norm(name), _norm(name) + _norm(t)):
                    name = f"{t} {name}" if d.startswith(_norm(t)) else f"{name} {t}"
                    break
        h["vendor_name"] = name
        if not h.get("customer_name"):         # no "Bill to" label: the other company above the item table, with an address
            mine_at = _norm(address(seg, name) or "")
            for k in sorted(ranked[1:], key=lambda k: (not SUFFIX.search(k[1]), k[2].row)):
                if not SUFFIX.search(k[1]) and (not POSTCODE.search(address(k[2], k[1]) or "") or _norm(k[1]) in mine_at or len(k[1].split()) < 2):
                    continue
                if _norm(name)[:10] not in _norm(k[1]) and k[2].page == first_page and k[2].row < (min(table) if table else last_row / 2) \
                        and (a := address(k[2], k[1])):
                    h["customer_name"], h["customer_address"], conf["customer_name"] = k[1], a, (0.65 if seg.row <= k[2].row else 0.5) * k[2].conf        # the seller usually comes first; if not, ask for a look
                    customer_segs = [k[2]]
                    break
        conf["vendor_name"] = min(0.97, 0.55 + 0.08 * (sc + min(n, 3))) * max(seg.conf, 0.7)
        places = [s for r in rows for s in r if _norm(name)[:14] in _norm(s.text) and s not in customer_segs]
        to_pay = lambda s: bool(re.search(r"remit", " ".join(q.text for q in rows[max(s.row - 1, 0)]), I))          # where to send a cheque is not where the vendor sits
        theirs = [a for s in customer_segs if (a := address(s, ""))]
        mine = lambda a: not is_own(a) and not any(_same_place(a, t) for t in theirs)
        found = [a for s in sorted([seg, *places], key=to_pay) if (a := address(s, name)) and mine(a)]
        h["vendor_address"] = next(filter(POSTCODE.search, found), found[0] if found else None)
        if not h["vendor_address"]:
            for s in sorted(places, key=to_pay):       # "Name, Street, Town, Postcode" on one line
                i = s.text.lower().find(name.lower()[-8:])
                tail = s.text[i + 8:].strip(" ,.-") if i >= 0 else ""
                if (code := POSTCODE.search(tail)) and len(tail) < 160 and mine(tail):
                    h["vendor_address"] = tail[:code.end()] if len(tail) - code.end() > 25 else tail
                    break
            else:
                h["vendor_address"] = _address_elsewhere(rows, mine)
    elif domains:       # the name is only in a logo image: the e-mail or web domain is the best clue left
        h["vendor_name"], conf["vendor_name"] = max(domains, key=len).capitalize(), 0.45


# ------------------------------------------------------------------ references, bank, tax
SHIP_TO = r"\b(?:ship(?:ping|ped)?|deliver(?:y|ed)?)\s*(?:to\b|address)|^consignee"


def _state(text: str) -> str | None:
    """The GST state code in "27", "27-Maharashtra", "MH" or "Maharashtra (27)"."""
    m, said = re.match(r"\W*(\d\d)\b", text), re.sub(r"[^a-z]+", " ", text.lower()).strip()
    return m[1] if m and m[1] in STATES else next((c for c, (short, name) in STATES.items() if said == short.lower() or said.startswith(name.lower())), None)


def _references(rows, text, h, conf):
    def put(key, cands, c=0.95):
        if key == "po_number":                 # "Order/Bill No 88": that number is taken
            cands = [x for x in cands if x[1] != h.get("invoice_number")]
        if cands and not h.get(key):
            h[key], conf[key] = cands[0][1], c * cands[0][2].conf

    put("po_number", _labelled(
        rows, r"\b(?:purchase order|customer order|your order|order\b(?!\s*/\s*inv| (?:total|value|amount|amt)\b))\s*(?:no\b|number|num\b|ref(?:erence)?\b|#|n\.)?[.:]*|\bL?P[./]?\s?O\.?\s*(?:/\s?wo\b\.?\s*)?(?:no\b\.?(?:\s*(?:&|and|/)\s*(?:date|dt)\b)?|number|#|id\b|/? ?ref(?:erence)?\b)?\s*(?:[.:#]|-(?!\d{1,7}\b))*(?=\s|\d{8}|$)",
        _po, 2, veto=r"(?:sales order|box|post|telephone|order date|~\s?q)"))
    put("po_number", _labelled(rows, r"\b(?:purchase order|(?:customer|your) order|P\.?O\.?)\s*(?:no\b|number|num\b|#|ref\b)[.:]*", _id, 1), 0.9)          # so labelled, it may be short or mostly letters
    if not h.get("po_number"):
        m = re.search(r"\bPO(?:[\s:#]+-?\s*|-?(?=\d{8}))(\d{5,12})\b|\b(PO-?\d{4,7})\b", text)
        if m:
            h["po_number"], conf["po_number"] = m[1] or m[2], 0.9
    put("SO_number", _labelled(rows, r"\bsales order\s*(?:no|number)?[.:]*|\bS\.?O\.?\s*(?:no|number)[.:]*", _po, 1), 0.85)
    put("BL_number", _labelled(rows, r"\bbill of lading\s*(?:no|number)?[.:]*|\bB/?L\s*(?:no|number)\b[.:]*|\bM?AWB\s*(?:no)?\b[ .:]*", _id, 1))
    put("reference_number", _labelled(
        rows, r"\b(?:your|our|customer|payment|job)?\s*ref(?:erence)?\b\s*(?:no|number)?[.:]*",
        lambda t: (_id(t) and re.search(r"[1-9]", t) and t.strip(" -")[:60]) or None, 1, veto=r"(?:despatch|please use|use invoice)"), 0.85)
    if h.get("reference_number") in (h.get("invoice_number"), h.get("po_number")):
        h["reference_number"] = None
    # Cells of one row are two spaces apart in the text, so a value ends there.
    m = re.search(r"terms?\s*(?:of payment)?\s*[:\-]?\s*((?:strictly |net |nett |within |no later than )\d(?:[^\n ]| (?! )){0,40}|\d{1,3} ?days(?:[^\n ]| (?! )){0,30})", text, I)
    for line in text.split("\n") if not m else ():
        if re.search(r"\bpay|terms|\bdue\b|settle|transfer|\bnett?\b", line, I):
            m = m or re.search(r"\b((?:strictly |within |due in )?\d{1,3} days(?: (?:net|nett|eom|from (?:the )?(?:date of )?invoice(?: date)?|of invoice))?|payable immediately)\b", line, I)
    h["payment_terms"] = re.sub(r"\s+", " ", m[1]).strip(" .,:") if m else None

    flat = re.sub(r"[ \u00a0]+", " ", text)
    ibans = {}
    for m in re.finditer(r"\b([A-Z]{2}\d{2}(?: ?[A-Z0-9]{2,4}){3,8})", flat):
        raw = m[1].replace(" ", "")
        hit = next((raw[:n] for n in range(min(34, len(raw)), 14, -1) if iban_ok(raw[:n])), None)
        if hit:
            ibans.setdefault(hit, flat[max(0, m.start() - 110):m.start()])
    if ibans:       # several accounts: the one headed with the invoice's currency
        cur = currency_of(" ".join(l for l in text.split("\n") if re.search(r"total|amount due|payable", l, I))) or "-"
        last = lambda before: max(before.rfind(f"{c} ") for c in ("GBP", "EUR", "USD"))
        h["vendor_iban"] = next((i for i, before in ibans.items() if last(before) >= 0 and before[last(before):].startswith(cur)), next(iter(ibans)))
    m = re.search(r"\b(?:sort ?code|S/C)[^\d\n]{0,12}(\d{2} ?-? ?\d{2} ?-? ?\d{2})\b", flat, I)
    if m:
        d = re.sub(r"\D", "", m[1])
        h["vendor_sort_code"] = f"{d[:2]}-{d[2:4]}-{d[4:]}"
    # "Account no." near the top is usually the customer's number with the supplier. A bank account stands beside bank words.
    lines = flat.split("\n")
    bank = [i for i, l in enumerate(lines) if re.search(r"sort ?code|\bS/C\b|ifsc|iban|swift|\bbank\b", l, I)]
    accounts = [(min((abs(flat.count("\n", 0, m.start()) - b) for b in bank), default=99), m[1])
                for m in re.finditer(r"\b(?:current|savings?|bank)?(?:acc(?:oun)?t?|a/c)\.?\s*(?:no|num|number)?\b\.?\s*[:.\-]*\s*(\d{7,18})\b", flat, I)]
    h["vendor_account_no"] = min(accounts)[1] if accounts and min(accounts)[0] <= 3 else None
    for i in bank if not (h.get("vendor_sort_code") or h["vendor_account_no"]) else ():       # both printed without a label
        near = "\n".join(lines[i:i + 5])
        code, number = re.search(r"(?<![\d-])\d\d-\d\d-\d\d(?![\d-])", near), re.search(r"(?<![\d-])\d{8}(?![\d-])", near)
        if code and number:
            h["vendor_sort_code"], h["vendor_account_no"] = code[0], number[0]
            break
    if (h.get("vendor_iban") or "").startswith("GB"):        # a UK IBAN contains both, and its checksum has been verified
        d = h["vendor_iban"]
        h["vendor_sort_code"], h["vendor_account_no"] = f"{d[8:10]}-{d[10:12]}-{d[12:14]}", d[14:]
    m = re.search(r"\b([A-Z]{4}0[A-Z0-9]{6})\b", flat)
    h["vendor_ifsc"] = m[1] if m else None
    m = re.search(r"\b((?:[A-Z][\w&.]+ ){0,4}Bank(?: of [A-Z]\w+| [Pp][Ll][Cc]| L(?:td|TD))?)\b(?! (?:Details|Account|Transfer|Name|Payment))", flat)
    names = r"\b(Barclays|HSBC|Lloyds|Nat[Ww]est|Santander|Citibank|JP Morgan Chase|Royal Bank of Scotland|Metro Bank|HDFC|ICICI|Axis)\b"
    k = re.search(names, flat)
    h["vendor_bank_name"] = (m[1].strip() if m and k and k[1] in m[1] else k[1] if k else None)

    # GSTINs: the one beside the customer belongs to the buyer
    gst = [(s, g) for r in rows for s in r for g in gstins(s.text)]
    ship = [(s, g) for s, g in gst if (label := next((q for r in reversed(rows[max(0, s.row - 10):s.row]) for q in r if min(q.x1, s.x1) > max(q.x0, s.x0)
            and re.search(rf"{SHIP_TO}|{CUSTOMER}|{SELLER}", q.text, I)), None)) and re.search(SHIP_TO, label.text, I) and not re.search(r"\bbill", label.text, I)]
    if ship:
        h["ship_to_gstin"] = ship[0][1]
        gst = [x for x in gst if x not in ship] or gst
    if gst:
        cust = [s for r in rows for s in r if h.get("customer_name") and _norm(h["customer_name"])[:10] in _norm(s.text)]
        # Below the name counts as nearer than above it: the seller's own number often stands right above "To:".
        near = lambda s: min(((s.y0 - c.y0 if s.y0 > c.y0 - 3 else 3 * (c.y0 - s.y0) + 40) + max(0, s.x0 - c.x1, c.x0 - s.x1) for c in cust if c.page == s.page), default=1e9)
        uniq = {}
        for s, g in gst:
            uniq[g] = min(uniq.get(g, 1e9), near(s))
        order = sorted(uniq, key=uniq.get) if cust else list(uniq)[1::-1]           # no customer to measure from: the seller's stands first
        if len(order) > 1:
            h["buyer_gstin"], h["vendor_gstin"] = order[0], order[1]
        else:
            h["vendor_gstin"] = order[0]
        for who in ("vendor", "buyer"):
            if h.get(f"{who}_gstin"):
                h[f"{who}_state_code"] = h[f"{who}_gstin"][:2]
        if ship and len(order) == 1 and any(0 < ship[0][0].row - c.row < 9 for c in cust):          # the only customer named is the consignee
            h["buyer_gstin"] = ship[0][1]
        h["vendor_tax_id"], conf["vendor_tax_id"] = h["vendor_gstin"], 0.97 if gstin_ok(h["vendor_gstin"]) else 0.7
        h["gst_type"] = "IGST" if h.get("igst_amount") else "CGST_SGST" if h.get("cgst_amount") else None
    else:
        _vat(rows, h, conf)
    if place := _labelled(rows, r"\bplace of supply\b(?: ?\(?state\)?)?", _state, 2):
        h["place_of_supply"], h["place_of_supply_name"] = place[0][1], STATES[place[0][1]][1]
    m = re.search(r"\bIRN\b\D{0,8}([0-9a-f]{64})\b", flat, I)
    if m:
        h["irn"], h["einvoice_applicable"] = m[1], True
    m = re.search(r"\back(?:nowledgement)?\s*no\.?\s*:?\s*(\d{10,20})", flat, I)
    h["ack_no"] = m[1] if m else None
    m = re.search(r"reverse charge\s*[:\-(]*\s*(yes|no|y|n)\b", flat, I)
    h["reverse_charge"] = {"y": "Yes", "n": "No"}[m[1][0].lower()] if m else None


VAT_ID = re.compile(r"\b(?:([A-Z]{2})\s?)?(\d{3}\s?\d{4}\s?\d{2}|\d\d-\d{7}|\d{15}|\d{8,9}[A-Z]|\d{8,12})( ?RT ?\d{4})?\b")        # UK/EU, US, Gulf, Singapore, Canada


def _vat(rows, h, conf):
    """Vendor VAT number: a labelled id that is not the customer's own."""
    own_cust = {re.sub(r"\D", "", t) for t in settings.own_tax_ids.split(",") if t.strip()}
    own_cust |= {re.sub(r"\D", "", m[2]) for r in rows for s in r
                if re.search(r"customer vat|your vat", s.text, I) for m in VAT_ID.finditer(s.text)}
    cust_name = _norm(h.get("customer_name") or "") or "\0"
    cust_segs = [s for r in rows for s in r if cust_name in _norm(s.text)]
    cands = []
    rx = re.compile(r"\b(?:vat|tax\s*id|gst|hst|trn|ein|tax reg|p\.? ?iva|tva)\b[^\d]{0,28}", I)
    for row in rows:
        for seg in row:
            for m in rx.finditer(seg.text):
                pool = [(0.0, seg.text[m.start():])]
                if not VAT_ID.search(seg.text[m.start():]):
                    pool = [(d + 0.5, s.text) for d, s in _neighbours(rows, seg, 2)]
                for d, t in pool:
                    v = VAT_ID.search(re.sub(r"^\D*?(?=\b[A-Z]{2}\s?\d|\d)", "", t, count=1)) or VAT_ID.search(t)
                    if not v:
                        continue
                    digits = re.sub(r"\D", "", v[2])
                    if digits in own_cust or find_date(t[:12]):
                        continue
                    cc = v[1] if v[1] and v[1] not in ("NO", "ID") else ""
                    near = min((abs(seg.y0 - c.y0) + 0.4 * abs(seg.x0 - c.x0) for c in cust_segs if c.page == seg.page), default=999)
                    score = (2 if uk_vat_ok(digits) or cc and cc != "GB" else 0) - d - (1.5 if near < 110 else 0) \
                        - (2 if re.search(r"customer|invoice-to", seg.text, I) else 0)
                    cands.append((score, cc + (v[2] if re.search("[-A-Z]", v[2]) else digits) + (v[3] or ""), digits))
                    break
    if cands:
        s, v, d = max(cands, key=lambda c: c[0])
        h["vendor_tax_id"], conf["vendor_tax_id"] = v, 0.96 if s >= 1.4 else 0.75
    elif m := re.search(r"\bT\d{13}\b", " ".join(s.text for r in rows for s in r)):        # the number of a Japanese tax invoice
        h["vendor_tax_id"], conf["vendor_tax_id"] = m[0], 0.9


# ------------------------------------------------------------------ line items
COLS = {
    "line_no": r"^(?:sr\.?|sn|s/n|s[lr]?\.? ?no\.?|s[li1]\.?|serial(?: no\.?)?|line|no\.?|#|pos)$",
    "quantity": r"^(?:\w+/)?(?:(?:total|billed|ordered|supplied|shipped|actual|delivered) )?(?:qty\.?|quantit|q\.?t[yàé]|units|hours|nos\.?|(?:number|no\.?|count) of|how many|count$|numbers$|volume$|pcs|pieces|wazan|vajan|matra|nag$|cantidad|menge|संख्या|नग|मात्रा)",
    "unit": r"^(?:uom|unit of|per)$",
    "unit_price": r"^(?:rate|unit price|price|(?:unit )?cost(?: per|/| each)|unit cost|each$|per (?:unit|piece|pc|kg|item)|bhaa?v|dar$|daam|k[ie]+mat|hourly|daily|(?:day|month|basic)(?:ly)? rate|fees?$|selling|unit|charge rate|prix|prezzo|precio|दर|भाव)",
    "tax_percent": r"^(?:(?:vat|tax|[cis]?gst|hst|tva|iva)(?: ?%| rate)?)$",
    "tax_amount": r"^(?:vat amount|tax amount|vat total)$",
    "gross": r"^(?:gross|gross amount)",
    "hsn_code": r"^(?:hsn|sac)",
    "reference_code": r"^(?:item|(?:item |product |stock |part )?code|product(?: id)?|part no|r[eé]f|sku|article|awb|cat(?:alogue)? no)$",
    "amount": r"^(?:amount|total|net|net amount|value|(?:standard )?charges$|fees?$|line total|price eur|rs\.?|cost|amt|sum$|ext(?:ended|\.)? |taxable|ra[kq]am|raa?shi|rupees$|montant|importo|importe|betrag|रक्कम|राशि|मूल्य)",
    "description": r"^(?:description|particulars?|item description|activity|details|service|goods|product|item|medicine|maal|saa?maa?n|vivaran|material|name of|work|nature of|descri[a-z]+|d[eé]signation|विवरण|service description)",
}
COLS = {k: re.compile(v, I) for k, v in COLS.items()}
SURE = {k: re.compile(v, I) for k, v in {              # one of these words anywhere in a short heading settles it: "Net Qty", "Sale Rate", "Rate of Tax"
    "tax_percent": r"^[cis]?gst\W*%|\b(?:[cis]?gst|vat|tax)\b.*(?:%|\brate\b)|\brate of (?:tax|gst|vat)\b",
    "hsn_code": r"\b(?:hsn|sac)\b",
    "quantity": r"^(?:units?|items?|pcs|nos) (?:sold|supplied|billed|ordered|shipped|delivered)\b|\bq(?:ua?n|n)?ty\b|\bquan\b|\bquantity\b|^q$|^(?:no\.? of )?(?:pieces|pcs)$",
    "unit": r"^u\.?\s?o\.?\s?m\b|^u/m$|^unit ?(?:of measure|desc\w*|type|name|/ ?pack)|^measure(?: unit)?$",
    "unit_price": r"^(?!.*\b(?:total|ext\w*|line|net price)\b).*(?:\b(?:rate|price)\b|(?:\bper|/) ?(?:unit|pcs?|piece|item|each)\b)|^unit value|^(?:item|product) cost$|^tariff$",
    "amount": r"\b(?:item|line|bill|final|product|row) (?:total|value|amount|amt|sum|net)\b|^sub[\s-]*total$|^extension$",
}.items()}


def _meanings(heading: str) -> list[str]:
    t = heading.strip(" .:")
    sure = next((k for k, rx in SURE.items() if len(t) < 26 and rx.search(t)), None)
    return [sure] if sure else [k for k, rx in COLS.items() if rx.match(t)]


COUNTED = re.compile(r"^(?:hrs|days?|nights?|weeks?|months?|trips?|plates?|persons?|pax|weight|kgs?)$", I)     # a quantity when it is the whole heading, not in "Week End"
ASIDE = re.compile(r"^(?:mrp|batch|lot|exp(?:iry|\.)?|mfg|mfr|pack(?:ing)?|date|serial)(?: ?(?:no\.?|date|code))?$", I)         # columns the JSON has no key for
STOP = re.compile(r"^(?:(?:total|amount|amt|net|sum|value|price)\b.{0,16}\b(?:after|incl\w*\.?|with) (?:tax|gst|vat)\b|.{0,24}\b(?:before|without|excl\w*\.?) (?:tax|gst|vat)\b|sub\s*-?total|jod\b|kul\b|final\b|net amt|amount before|gross total|total|totals:?|grand total|net amount|net value|nett|vat total|amount due|taxable|vat @|less\b|"
                  r"bank details|vat code|vat summary|vat analysis|tax summary|cost nett|vat\s*:|insurance value|all cheques|payment terms|terms|e\. ?& ?o|"
                  r"(?:\S+ )?\(?in words|rupees [a-z]+ |net payable|टोटल|कुल|एकूण|due date|deliver(?:ed|y) (?:to|address)|goods\b|payment details|rate applicability)", I)
SKIP = re.compile(r"carr(?:y|ied) forward|(?:carry |carried )back|brought forward|^[BC]/F\b|^page \d|registered (?:company|office)|registration no", I)
PANEL = re.compile(r"(?:due|invoice|order|issue) date|(?:invoice|po|order) (?:no|num)|payment|bank\b|iban|account|a/c", I)
SPLIT = re.compile(r"\d{1,3}(?: \d{3})+,\d\d(?!\d)|\S+")
HEAD = re.compile(r"unit price|vat rate|vat ?%|net amount|vat amount|gross amount|total amount|tax (?:rate|type|amount)|\S+", I)
NUMERIC = ("quantity", "unit_price", "amount", "tax_percent", "tax_amount", "gross", "line_no")


def _split_heading(s: Seg) -> list[Seg]:
    """"HSN No. Quantity supplied": two headings with hardly a gap. "Unit price" and "HSN code" stay one."""
    meaning = lambda t: next(iter(_meanings(t)), None) or (COUNTED.match(t.strip(" .:")) and "quantity") or (ASIDE.match(t.strip(" .:")) and "aside") or None
    for m in re.finditer(r"(?<=\s)\S|(?<=[a-z.])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", s.text):
        head, rest = s.text[:m.start()].strip(), s.text[m.start():]
        if re.fullmatch(r"(?:total|per|(?:net |gross |basic )?unit|net|gross|basic|.*\b(?:excl\w*|incl\w*|before|after|without|with)\.?|(?:name|nature|description|number|no\.?|count) of|.*(?:&|\b(?:and|per)|/))", head, I) or rest[0] in "#%&/":
            continue                           # half a heading
        a, b = meaning(head), meaning(rest)
        if a == "line_no" and not b and LETTERS.match(rest):
            b = "description"                  # "Sno. Procedure"
        if a and b and a != b and not re.match(r"(?:nos?|number|per)\b" if re.match(r"q(?:ua?n|n)?ty|quan", head, I) and " " not in head else r"(?:code|name|no|number|id|%|amount|amt|price|rate|cost|value|total|sum|net|desc\w*|details|particulars?|per|rs|inr)\b" if " " not in head else r"(?:per\s|rs\b|inr\b|of\b|amount\b|amt\b|(?:no|number)\b(?!\.? of))", rest, I):
            cut = s.x0 + (s.x1 - s.x0) * m.start() / len(s.text)
            return [replace(s, text=head, x1=cut), *_split_heading(replace(s, text=rest, x0=cut))]
    return [s]


def _columns(rows):
    """Column name -> (x0, x1) for a heading that may be stacked over several lines."""
    cols, segs = {}, []
    for s in (s for r in rows for s in r):
        over = next((o for o in segs if s.cell and o.cell == s.cell and min(o.x1, s.x1) > max(o.x0, s.x0)), None)
        if over:                               # "Unit" above "Price" in one ruled cell
            segs[segs.index(over)] = replace(over, text=f"{over.text} {s.text}", x0=min(over.x0, s.x0), x1=max(over.x1, s.x1))
        else:
            segs.append(s)
    segs = [part for s in segs for part in _split_heading(replace(s, text=re.sub(r"(?<=\w)\s*\([^()]{1,4}\)$", "", s.text)))]            # "Fees (£)"
    unit_only, cost = re.compile(r"(?:units?|per|uom|u/m)\W*", I), re.compile(r"cost\W*", I)
    summed = any(COLS["amount"].match(s.text) and not cost.fullmatch(s.text) for s in segs)
    priced, counted = (any((k in _meanings(s.text) or summed and cost.fullmatch(s.text)) and not unit_only.fullmatch(s.text) for s in segs) for k in ("unit_price", "quantity"))
    for s in segs:                             # a second "Price" is not the unit price again but the next meaning that fits
        name = next((k for k in _meanings(s.text) if k not in cols), None)
        if not name and _meanings(s.text) == ["quantity"] and "line_no" not in cols and cols["quantity"][0] == min(q.x0 for q in segs):
            cols["line_no"], name = cols.pop("quantity"), "quantity"          # "Nos  Goods  Units sold": the first one numbers the rows
        if _meanings(s.text) == ["line_no"] and "quantity" not in cols and any(q.x0 < s.x0 and {"description", "hsn_code"} & {*_meanings(q.text)[:1]} for q in segs):
            name = "quantity"                  # "No." further right counts pieces
        if priced and (counted or "quantity" in cols) and unit_only.fullmatch(s.text) and "unit" not in cols:
            name = "unit"                      # beside "Rate" it says kg or box, alone it is the price
        if summed and cost.fullmatch(s.text) and "unit_price" not in cols:
            name = "unit_price"                # "Cost" beside "Amount"
        if not name and "amount" in cols and re.match(r"total", s.text, I):
            name = "gross"                     # "Net amount ... Total amount"
        name = name or (COUNTED.match(s.text.strip(" .:")) and "quantity") or (ASIDE.match(s.text.strip(" .:")) and s.text.strip(" .:").capitalize())
        if name and name not in cols:
            cols[name] = (s.x0, s.x1)
            continue
        unit = (s.x1 - s.x0) / max(len(s.text), 1)
        parts = [(k, m) for m in HEAD.finditer(s.text) if (k := next(iter(_meanings(m.group())), None)) and k not in cols]
        for k, m in parts:
            cols[k] = (s.x0 + m.start() * unit, s.x0 + m.end() * unit) if len(parts) > 1 else (s.x0, s.x1)          # "Food Item" is one heading
    if "Mrp" in cols and "unit_price" not in cols:
        cols["unit_price"] = cols.pop("Mrp")
    if "gross" in cols and "amount" not in cols:
        cols["amount"] = cols.pop("gross")
    if "unit_price" in cols and not {"amount", "quantity"} & set(cols):
        cols["amount"] = cols.pop("unit_price")                  # "Description ... Price", and nothing to multiply it with
    if "description" not in cols and "reference_code" in cols:
        cols["description"] = cols.pop("reference_code")
    return cols


def _header_row(rows):
    best = None
    for i, row in enumerate(rows):
        if sum(len(s.text) for s in row) > 160:
            continue
        for depth in (1, 2, 3):
            block = rows[i:i + depth]
            if len(block) < depth or block[-1][0].page != row[0].page or block[-1][0].y0 - row[0].y0 > 12 * depth + 4:
                break
            if depth > 1 and any(re.search(r"\d|^:|:\s*\S", s.text) for r in block for s in r):          # an address or an invoice number above the table
                break
            cols = _columns(block)
            useful = {"quantity", "unit_price", "amount", "description"} & set(cols)
            if len(useful) >= 2 and ({"amount", "unit_price"} & set(cols) or {"description", "quantity"} <= set(cols)):
                score = len(COLS.keys() & cols) + 2 * len(useful) - i / 500 - 0.6 * (depth - 1) - 4 * any(re.search(r":\s*\S|\d{4}", s.text) for r in block for s in r)       # "Fee Receipt No: 2165" is no heading
                if best is None or score > best[0]:
                    best = (score, i, depth, cols)
    if best:
        _by_content(rows, *best[1:])
    return best or _heading_by_sums(rows)


UNIT = re.compile(r"(?:kgs?|gms?|g|mg|ml|qtl|quintals?|t|mt|tons?|tonnes?|l|lt|ltrs?|lit(?:re|er)s?|mtrs?|m|m2|m3|cbm|met(?:re|er)s?|ft|sq\.?(?:ft|m)|sft|inch|pcs?|pieces?|nos?|numbers?|units?|each|ea|sets?|pairs?|box(?:es)?|bags?|pkts?|packs?|packets?|cases?|cartons?|ctns?|"
                  r"crates?|bundles?|bdl|dozens?|dz|doz|rolls?|reams?|sheets?|pads?|pallets?|bottles?|btl|cans?|tins?|jars?|drums?|strips?|tabs?|vials?|plates?|persons?|pax|rooms?|nights?|days?|hrs?|hours?|weeks?|months?|years?|trips?|visits?|jobs?|cnt|lots?|diecut)\.?", I)


def _by_content(rows, start, depth, cols):
    """What stands in a column says more than its heading: "Menu Item", "Head", "Charges for" above words are descriptions, "Pack" or "UQC" above kg, kg, box are units."""
    heads = sorted((part for r in rows[start:start + depth] for s in r for part in _split_heading(s)), key=lambda s: s.x0)
    lines = [r for r in rows[start + depth:start + depth + 15] if len(r) > 2 and r[0].page == rows[start][0].page and amount(r[-1].text) is not None]
    over = lambda s: next((k for k, (a, b) in cols.items() if min(s.x1, b) > max(s.x0, a)), None)
    letters, words = Counter(), Counter()
    for s in (s for r in lines for s in r[:-1]):
        head = max((i for i, x in enumerate(heads) if x.x0 <= s.x0 + 6), default=0)
        letters[head] += len(re.findall(r"[^\W\d_]", s.text))
        words[head] += bool(UNIT.fullmatch(s.text.strip()))
    if letters and depth == 1:
        i, n = letters.most_common(1)[0]
        known = over(heads[i])
        if n > 3 * len(lines) and known not in ("description", "reference_code", "hsn_code", "line_no") and not any(letters[j] for j, x in enumerate(heads) if over(x) == "description"):
            cols.pop(known, None)
            cols["description"] = (heads[i].x0, heads[i].x1)
            if "amount" not in cols and "gross" in cols:
                cols["amount"] = cols.pop("gross")
        for j, x in enumerate(heads):
            if j > i and words[j] and (over(x) == "unit" or "unit" not in cols and words[j] >= 0.6 * len(lines) and (over(x) or "Pack").startswith(("Pack", "quantity", "unit_price"))):
                cells = [x, *(s for r in lines for s in r if x.x0 - 6 <= s.x0 < x.x1 and UNIT.fullmatch(s.text.strip()))]
                cols.pop(over(x), None)
                cols["unit"] = (min(s.x0 for s in cells), max(s.x1 for s in cells))
    if "description" not in cols:              # nothing below tells: the first heading that means nothing to us
        other = [s for s in heads if LETTERS.search(s.text) and not over(s)]
        if other:
            cols["description"] = min((s.x0, s.x1) for s in other)


def _heading_by_sums(rows):
    """No heading we can read. The rows where quantity x price = amount are the table all the same."""
    table = [_tokens(r) for r in rows]
    found = _product(table)
    if not found:
        return None
    (q, p, a), fits = found
    first = min(fits)
    if len(fits) < 2 and not _columns([rows[first - 1]]):          # one row alone could be chance, unless something like a heading stands above it
        return None
    texts = [t for i in fits for t in table[i][0] if LETTERS.search(t[0]) and t[2] < p[1]]
    if not first or not texts:
        return None
    left = min(t[1] for t in texts)
    above = {k: c for k, c in _columns([rows[first - 1]]).items() if k in ("line_no", "hsn_code", "unit", "tax_percent", "reference_code") and not any(min(c[1], n[1]) > max(c[0], n[0]) for n in (q, p, a))}
    return 0, first - 1, 1, above | {"quantity": q[:2], "unit_price": p[:2], "amount": a[:2], "description": (left, max(t[2] for t in texts if t[1] - left < 30))}


def _product(table, hints=None):
    """The number columns where quantity x price = amount: ((x0, x1, right edge) of each, the rows that fit). What a table says in figures needs no heading."""
    groups = [(edge, dict(vals)) for edge, vals in _number_columns(table) if vals]
    best = None
    for a_edge, a in groups:
        for n, (x_edge, x) in enumerate(groups):
            for y_edge, y in groups[n + 1:]:
                if a_edge in (x_edge, y_edge):
                    continue
                fits = [i for i in a if i in x and i in y and a[i] and abs(x[i] * y[i] - a[i]) <= max(0.011, 0.0006 * abs(a[i]))]
                sure = sum(x[i] != 1 != y[i] for i in fits)
                score = (len(fits), sure, a_edge, min(x_edge, y_edge))
                rows_of = sum(fits[0] <= i <= fits[-1] for i in a) if len(fits) > 2 or fits and not hints else len(a)          # the totals below may still be in the column
                if fits and len(fits) >= 0.6 * rows_of and (best is None or score > best[0]):
                    best = (score, (x_edge, x), (y_edge, y), a_edge, fits)
    if not best or not (best[0][1] or best[0][0] > 1 or hints):
        return None
    _, x, y, a_edge, fits = best
    if x[0] > y[0]:
        x, y = y, x
    span = lambda edge: (min(n[1] for i in fits for n in table[i][1] if abs(n[2] - edge) < 11), max(n[2] for i in fits for n in table[i][1] if abs(n[2] - edge) < 11), edge)
    over = lambda edge, k: int(k in hints and min(span(edge)[1], hints[k][1]) > max(span(edge)[0], hints[k][0]))      # int: OCR positions are numpy numbers
    cents = lambda g: any(v != int(v) for i, v in g[1].items() if i in fits)
    price = lambda edge: hints and 2 * over(edge, "amount") + over(edge, "unit_price") - 2 * over(edge, "quantity") - over(edge, "unit") or 0          # "Amount" over a column that is not the amount: the price
    said = price(x[0]) - price(y[0]) if hints else 0
    paise = lambda g: all(re.search(r"[.,]\d\d$", n[4]) for i in fits for n in table[i][1] if abs(n[2] - g[0]) < 11)
    counted = lambda g: not paise(g) and sum(any(UNIT.fullmatch(t[0]) and n[1] < t[1] <= n[2] for t in table[i][0]) for i in fits for n in table[i][1] if abs(n[2] - g[0]) < 11) > len(fits) / 2
    if counted(x) != counted(y):               # "4 pkt", "2 days": pieces, whatever the headings say
        said = -1 if counted(x) else 1
    elif not (price(x[0]) and price(y[0])) and paise(x) != paise(y):          # at most one of the two headings is known: 420.00 is the price, 3 or 18.4 the quantity
        said = 1 if paise(x) else -1
    if said > 0 or said == 0 and cents(x) and not cents(y):           # the price stands first
        x, y = y, x
    return (span(x[0]), span(y[0]), span(a_edge)), fits


def _body(rows, start, depth, cols):
    """Rows belonging to the table, following it over pages when it is not finished or its heading repeats."""
    left = min(c[0] for c in cols.values()) - 12
    beside = [i for i, r in enumerate(rows) if i >= start + depth and r[0].page == rows[start][0].page and r[0].x1 < left
              and any(left <= s.x0 < left + 40 and LETTERS.search(s.text) for s in r) and amount(r[-1].text) is not None]
    # A panel left of the table is not part of it. Its labels tell it from a column whose heading is unknown, such as the names of travellers.
    if len(beside) > 1 and any(PANEL.match(r[0].text) for r in rows[start + depth:beside[-1] + 1] if r[0].x1 < left):
        rows = rows[:start + depth] + [cut for r in rows[start + depth:] if (cut := [s for s in r if s.x1 >= left or s.page != rows[start][0].page])]
    title = [_norm(" ".join(s.text for s in r)) for r in rows[start:start + depth]]
    norms = [_norm(" ".join(s.text for s in r)) for r in rows]
    counts = {}
    for r in rows:
        k = (r[0].page, _norm(r[0].text)[:14])
        counts[k] = counts.get(k, 0) + 1
    after = min((c[0] for k, c in cols.items() if "description" in cols and c[0] > cols["description"][0]), default=1e9)
    done, page, i = False, rows[start][0].page, start + depth
    while i < len(rows):
        r = rows[i]
        if r[0].page != page:
            page = r[0].page
            again = next((j for j in range(i, len(rows)) if rows[j][0].page == page and norms[j] == title[0]), None)
            if again is not None:
                i, done = again + depth, False
                continue
        if not done:
            hit = next((s for s in r if STOP.match(s.text.strip())), None)
            # "Net Amount 21.00" under every item is a cell, not the end of the table
            cell = hit and re.match(r"net amount", hit.text, I) and any(
                re.search(r"\bsub\s*-?total", s.text, I) for x in rows[i + 1:] if x[0].page == page for s in x)
            if hit and not cell and counts.get((page, _norm(hit.text)[:14]), 0) < 2:
                done = True
            elif not any(SKIP.search(s.text) for s in r) and any(re.search(r"[^\W_]", s.text) for s in r) and not re.match(r"(?:add\b\W*|output )?(?:(?:[csi]|ut)gst|(?:central|state|integrated) (?:tax|gst))\b|round(?:ed|ing)?[ -]?off\b|rounding\b|r/o\b", r[0].text, I):
                if r[0].x0 >= after and LETTERS.search(r[0].text) and (amount(r[1].text) is not None if len(r) == 2 else len(r) == 1 and re.search(r":.*\d[.,]\d\d$", r[0].text)):         # a label right of the descriptions, and one figure: the totals begin
                    done = True
                    i += 1
                    continue
                yield r
            elif re.match(r"round(?:ed|ing)?\b|r/o\b", r[0].text, I):
                done = True
        i += 1


def _tokens(row, upto=0.0):
    """Split a row into text cells and numbers with their positions. upto: where the description column ends."""
    texts, nums, cells = [], [], []
    for s in row:                              # "1 job 3,800.00": two cells run together
        m = re.fullmatch(r"(\d[\d.,]* ?[A-Za-z]{1,7}\.?)\s+(\d[\d,]*\.\d\d)", s.text.strip())
        cut = m and s.x0 + (s.x1 - s.x0) * m.end(1) / m.end()
        cells += [replace(s, text=m[1], x1=cut), replace(s, text=m[2], x0=cut)] if m else [s]
    for s in cells:
        t = s.text.strip()
        if not re.search(r"[^\W_]", t):        # "-" in a cell: nothing to fill in
            continue
        masked = DATE.sub(lambda m: "x" * len(m.group()), t)     # a year or a day is not a quantity
        unit = (s.x1 - s.x0) / max(len(t), 1)
        if re.fullmatch(r"\d{7,}", t) or not re.search(r"\d", masked) or s.x1 < upto and re.match(r"(?:\d{1,3}[.)]?\s+)?[^\W\d_]{2}", t):
            texts.append((t, s.x0, s.x1))
        elif amount(masked) is not None or re.fullmatch(r"[\d.,]+ ?%", masked):
            nums.append((amount(masked.rstrip("% ")), s.x0, s.x1, "%" in masked, t))
        else:
            m = re.search(r"((?:(?:^|\s+)(?:[£€₹$]\s?)?-?[\d.,]*\d ?%?)+)(?:\s+(?:[A-Z]{1,2}|EUR|GBP|USD|INR|PLN))?$", masked)
            q = re.match(r"^([\d.,]+)\s*([A-Za-zÀ-ÿ][A-Za-zÀ-ÿ+]{0,7}\.?|[\u0904-\u0939][\u0900-\u097f]{0,9})$", masked)
            if q and amount(q[1]) is not None:
                nums.append((amount(q[1]), s.x0, s.x1 if s.x0 >= upto else s.x0 + len(q[1]) * unit, False, q[1]))          # the cell is lined up, not the figure in it: "42 dozen", "3 pcs"
                texts.append((q[2].replace("+", "t"), s.x0 + len(q[1]) * unit, s.x1))          # a handwritten t: "16 f+"
            elif m:
                if m.start():
                    texts.append((t[:m.start()].strip(), s.x0, s.x0 + m.start() * unit))
                for g in SPLIT.finditer(m[1]):
                    v = amount(g.group().rstrip("% "))
                    if v is not None:
                        a = m.start() + g.start()
                        nums.append((v, s.x0 + a * unit, s.x0 + (a + len(g.group())) * unit, "%" in g.group(), g.group()))
            else:
                texts.append((t, s.x0, s.x1))
    return texts, nums


def _number_columns(table) -> list[list]:
    """[right edge, [(row, value), ...]] for every column of numbers."""
    groups: list[list] = []
    for i, (_, nums) in enumerate(table):
        for v, x0, x1, pct, raw in nums:
            if pct or v >= 1e8:
                continue
            for g in groups:
                if abs(g[0] - x1) < 11:
                    g[1].append((i, v))
                    break
            else:
                groups.append([x1, [(i, v)]])
    return groups


def _gst_parts(h):
    """A GST label inside an item row stands beside several amounts. The tax says which one it is: IGST is all of it, CGST and SGST are half each."""
    gst, tax, cess = [k for k in ("cgst", "sgst", "igst") if h.get(f"{k}_amount")], h.get("tax_amount"), h.get("cess_amount") or 0
    if tax and gst in (["igst"], ["cgst", "sgst"]) and abs(sum(h[f"{k}_amount"] for k in gst) + cess - tax) > 0.02:
        for k in gst:
            h[f"{k}_amount"] = round((tax - cess) / len(gst), 2)


def _totals_from_rows(rows, h, conf):
    """No subtotal is printed, but the rows prove it: their net column and their tax column make up the total."""
    total, hd = h.get("total_amount"), _header_row(rows)
    if not total or not hd or conf.get("subtotal", 0) > 0.9:
        return
    columns = [(len(g[1]), round(sum(v for _, v in g[1]), 2)) for g in _number_columns([_tokens(r) for r in _body(rows, *hd[1:])])]
    pairs = {(s, x) for n, s in columns for k, x in columns if n == k and 0 < x < 0.45 * s and abs(s + x - total) < 0.02}
    if len(pairs) == 1 and (total in [s for _, s in columns] or "tax_amount" in hd[3]):
        h["subtotal"], h["tax_amount"] = pairs.pop()
        h["tax_percent"] = round(100 * h["tax_amount"] / h["subtotal"], 1)
        conf |= {"subtotal": 0.93, "tax_amount": 0.93, "total_amount": max(conf["total_amount"], 0.95)}


CHARGE = re.compile(r"\b(?:disc\w*|rebate|less|concession|deduct\w*|freight|transport\w*|cartage|carriage|packing|handling|loading|hamali|delivery|shipping|courier|insurance|charges?|forwarding|labour|round\w*|r/o)\b", I)


def _ledger(rows, end, run, h, conf) -> bool:
    """Below the table every line either adds to the sum of the rows or states it again: 900 + 90 + 81 + 81 = 1152. When that works out, the
    last figure stated is the total and the lines before it are tax, charges or discount, whatever they are called. True when that corrected something."""
    start = run = round(run, 2)
    if end is None or run <= 0:
        return False
    adds, stated = [], None
    for r in rows[end + 1:end + 18]:
        text = " ".join(s.text for s in r)
        m = re.fullmatch(rf"(?P<label>.*[^\W\d_].*?)[\s:=]+(?P<sign>\(?[-–+]?)\s*(?:{CUR}\s*)?(?P<v>-?\d[\d,. ]*?)\)?(?:\s*/-)?\D{{0,12}}", text, I)
        v = amount(m["v"]) if m else None
        if v is None or len([s for s in r if amount(s.text) is not None]) > 1:
            continue
        ro = adds[-1] if adds and abs(adds[-1][0]) < 1 else (0, "")
        if abs(v - run) < 0.011 or ro[0] and abs(v - run + 2 * ro[0]) < 0.011:            # a round off printed without its minus
            if abs(v - run) >= 0.011:
                adds[-1] = (-ro[0], ro[1])
            run, stated = v, len(adds)
        elif re.search(r"\b(?:advance|paid|received|previous|opening|balance|old due|past due|a/c|account|bank)\b", text, I):
            break                              # what was paid already, or is still owed from before
        elif len(taxes := [a for a, t in adds if not CHARGE.search(t)]) > 1 and abs(v - sum(taxes)) < 0.011:
            continue                           # "Total tax"
        else:
            v = -abs(v) if m["sign"].strip("(") in ("-", "–") or re.search(r"\bdisc|\bless\b|rebate|concession|deduct", m["label"], I) else v
            adds.append((v, m["label"]))
            run = round(run + v, 2)
    if not stated or stated < len(adds) and any(re.search(TAX, t, I) for _, t in adds[stated:]):         # nothing added, or the tax was already inside
        return False
    adds = adds[:stated]
    total = round(start + sum(v for v, _ in adds), 2)
    tax = round(sum(v for v, t in adds if v > 0 and not CHARGE.search(t) and re.search(r"gst|vat|v\.a\.t|tax|cess|duty|iva\b|mwst|\bust\b|tva|%|कर", t, I)), 2)
    h["_charges"] = [] if tax else [(t.strip(" :"), v) for v, t in adds if v >= 1]
    ro = sum(v for v, t in adds if abs(v) < 1 and re.search(r"round|r/o", t, I))
    halves = [v for v, t in adds if v > 0 and not CHARGE.search(t) and re.search(r"gst|tax", t, I)]
    if len(halves) == 2 and halves[0] == halves[1] and h.get("vendor_gstin") and not h.get("igst_amount"):              # central and state tax are always the same
        h["cgst_amount"] = h["sgst_amount"] = halves[0]
        h["gst_type"] = "CGST_SGST"
    if (h.get("total_amount"), h.get("tax_amount")) != (total, tax):
        h |= {"total_amount": total, "tax_amount": tax, "subtotal": round(total - tax - ro, 2)}
        h["tax_percent"] = round(100 * tax / h["subtotal"], 1) if tax else None
        conf |= {"total_amount": 0.95, "tax_amount": 0.94, "subtotal": 0.94}
        if ro:
            h["round_off"] = round(ro, 2)
        return True
    return False


def _amount_column(table, cols, subtotal, total=None):
    """Right edge of the amount column. The column that adds up to the subtotal wins over the heading."""
    groups = _number_columns(table)
    want = cols.get("amount") or cols.get("unit_price") or cols.get("quantity")
    near = lambda g: min(abs(g[0] - want[1]), abs(g[0] - want[0])) if want else 0
    if subtotal:
        exact = [g for g in groups if abs(sum(v for _, v in g[1]) - subtotal) < 0.06]
        if exact:                              # a tax summary repeats the total in one row: the items are the column with more rows
            return min(exact, key=lambda g: (-len(g[1]), near(g)))[0], True
        gross = [g for g in groups if total and abs(sum(v for _, v in g[1]) - total) < 0.06]
        if gross:
            return min(gross, key=near)[0], "gross"
    if not want:
        return None, False
    groups = [g for g in groups if want[0] - 30 < g[0] < want[1] + 45]
    return (min(groups, key=lambda g: near(g) - 2 * len(g[1]))[0], False) if groups else (None, False)


def _cell_text(segs, end) -> str:
    """The full text cells of the only item between two ruled lines, column by column. end: the last cell of its row."""
    words = lambda s: re.search(r"[^\W\d_]{4}|[\u0900-\u097f]{2}", s.text)
    number = lambda s: amount(s.text.rstrip("% ")) is not None and len(re.sub(r"\D", "", s.text)) < 7
    own = [s for s in segs if s.row == end.row and not number(s) and not re.fullmatch(CODE, s.text)] or sorted((s for s in segs if words(s)), key=lambda s: abs(s.y0 - end.y0))[:1]
    # A text belongs to the column it stands under, else to the one on its left: "TOUR NAME" and ": PARIS" are one cell.
    column = lambda q: next((n for n, s in enumerate(own) if min(q.x1, s.x1) > max(q.x0, s.x0)),
                            max((n for n, s in enumerate(own) if s.x0 < q.x0), default=None if number(q) else 0))      # a lone number in front is the row number
    out = []
    for n, s in enumerate(own):
        mates, block, y0, y1 = [q for q in segs if column(q) == n and q.row != end.row], [s], s.y0, s.y1
        while more := next((q for q in mates if q not in block and q.y0 - y1 < 1.6 * q.h and y0 - q.y1 < 1.6 * q.h), None):
            block.append(more)
            y0, y1 = min(y0, more.y0), max(y1, more.y1)
        out += [q.text for q in sorted(block, key=lambda q: (q.row, q.x0))]
    return " ".join(out)


def _line_items(rows, h, hd=None):
    hd = hd or _header_row(rows)
    if not hd:
        return []
    _, start, depth, cols = hd
    body = list(_body(rows, start, depth, cols))
    def figures(s):                            # an unknown heading with figures below it
        cells = [c.text for r in body for c in r if min(c.x1, s.x1 + 2) > max(c.x0, s.x0 - 2)]
        return sum(bool(re.fullmatch(r"[\d.,]+(?: ?[A-Za-z]{1,8}\.?)?", t.strip())) for t in cells) > 0.6 * len(cells)
    after = [c[0] for k, c in cols.items() if "description" in cols and k != "description" and c[0] > cols["description"][0]]
    after += [s.x0 for r in rows[start:start + depth] for s in r if "description" in cols and s.x0 > cols["description"][1] and figures(s)]
    table = [_tokens(r, min(after, default=0)) for r in body]
    begins = [round(n[1]) for _, nums in table for n in nums]
    lined_up = {x for x in begins if begins.count(x) > max(1, 0.6 * len(table))}
    for x in {s.x0 for r in rows[start:start + depth] for s in r} | lined_up:          # figures set flush left: give them one right edge, like all others
        flush = [(nums, n) for _, nums in table for n in nums if abs(n[1] - x) < 2.5]
        if len(flush) > 1 and max(n[2] for _, n in flush) - min(n[2] for _, n in flush) > 4:
            for nums, n in flush:
                nums[nums.index(n)] = (n[0], n[1], max(m[2] for _, m in flush), *n[3:])
    end = len(table)
    for _, column in _number_columns(table):   # a lone figure that repeats the sum above it is a subtotal, whatever it is called
        run = 0.0
        for n, (i, v) in enumerate(column):
            if n and abs(run - v) < 0.01 and (n > 1 or re.search(r"[.,]\d\d$", table[i][1][0][4])) and len(table[i][1]) == 1 < min(len(table[j][1]) for j, _ in column[:n]) \
                    and all(len(nums) < 2 for _, nums in table[i + 1:]):
                end = min(end, i)
            run += v
    table, body = table[:end], body[:end]
    ax, exact = _amount_column(table, cols, h.get("subtotal") or h.get("total_amount"), h.get("total_amount"))
    proof = _product(table, cols)
    if proof and (not exact or abs(proof[0][2][2] - ax) < 11):         # the figures decide which column is which, whatever the headings say
        for k, (x0, x1, edge) in zip(("quantity", "unit_price", "amount"), proof[0]):
            for other, (a, b) in [(o, c) for o, c in cols.items() if o not in ("description", k) and min(c[1], x1) > max(c[0], x0)]:
                if other == "unit" and x0 - a > 15:
                    cols[other] = (a, x0)
                elif x0 <= (a + b) / 2 <= x1:
                    del cols[other]
                else:                          # two headings printed as one: the figures show where the first ends
                    cols[other] = (a, x0) if a < x0 else (x1, b)
            apart = k not in cols or min(cols[k][1], x1) <= max(cols[k][0], x0)
            cols[k] = (x0, x1) if apart else (min(cols[k][0], x0), max(cols[k][1], x1))
        ax = proof[0][2][2]
    has_hsn = "hsn_code" in cols or bool(re.search(r"\b(?:hsn|sac)\b", " ".join(s.text for r in rows[start:start + depth] for s in r), I))
    if ax is None:
        return []
    key = "amount" if exact or "amount" in cols else "unit_price" if "unit_price" in cols else "quantity"
    others = [k for k in NUMERIC if k in cols and k != key]
    num_x = min((x0 for _, nums in table for v, x0, x1, pct, raw in nums if abs(x1 - ax) < 11), default=ax)
    items, pending = [], []
    busy = [cols[k] for k in (*NUMERIC, "unit", "hsn_code") if k in cols and k != "line_no"]
    # Text that only brushes a number column is still text; a number, or anything centred there, belongs to the column.
    inside = lambda s, a, b: min(s.x1, b) > max(s.x0, a) and (a <= (s.x0 + s.x1) / 2 <= b or not LETTERS.search(s.text) or re.fullmatch(r"[\d.,]+ ?[A-Za-z]{1,5}\.?", s.text))
    def aside(t, x0, x1):                      # the column of a code, batch number or date: known, but no part of the description
        return next((k for k, c in cols.items() if (k not in COLS or k == "reference_code" and re.fullmatch(r"(?=.*\d)[\w./-]{3,}", t)) and min(x1, c[1]) > max(x0, c[0])), None)
    texts_in = [s for r in body for s in r if s.x0 < num_x and not re.match(r"net amount$", s.text, I) and not any(inside(s, *c) for c in busy) and not aside(s.text, s.x0, s.x1)]
    for row, (texts, nums) in zip(body, table):
        hit = next((n for n in nums if abs(n[2] - ax) < 11 and not n[3]), None)
        cells, percents, counter = {}, [], None
        cells |= {k: c[0] if len(c) == 3 else c[4] for c in (*texts, *nums) if c is not hit and (k := aside(c[0] if len(c) == 3 else c[4], *c[1:3]))}
        packed = next((cells.pop(k) for k in list(cells) if k.startswith("Pack") and UNIT.fullmatch(str(cells[k]))), None)        # "13 days" under "Units  Packing"
        texts = [c for c in texts if not aside(*c)]
        rest = [n for n in nums if n is not hit and not aside(n[4], *n[1:3])]
        for v, x0, x1, pct, raw in rest:
            if has_hsn and re.fullmatch(r"\d{4}|\d{6}|\d{8}", raw) and (raw[:2] == "99" or "hsn_code" in cols and abs(x0 - cols["hsn_code"][0]) < 40):
                cells["hsn_code"] = raw
                continue
            if pct:
                percents.append(v)
                continue
            shared = lambda k: min(x1, cols[k][1]) - max(x0, cols[k][0])
            dist = lambda k: -shared(k) if shared(k) > 0 else min(abs(x0 - cols[k][1]), abs(x1 - cols[k][0]))
            free = [k for k in others if k not in cells and (k != "tax_percent" or v < 50 and not any(n[3] for n in rest))]
            k = min(free, key=dist, default=None)
            if k and dist(k) < 30:
                cells[k] = v
                counter = (v, x0, x1, pct, raw) if k == "line_no" else counter
        for c in [c for c in texts if has_hsn and "hsn_code" in cols and re.fullmatch(r"\d{8}", c[0]) and abs(c[1] - cols["hsn_code"][0]) < 40]:
            cells["hsn_code"] = c[0]
            texts.remove(c)
        words = [t for t, x0, x1 in texts if x0 < num_x and not re.fullmatch(CODE, t)]
        unit = next((t for t, x0, x1 in texts if "unit" in cols and re.fullmatch(r"[^\W\d]{1,8}\.?", t) and min(x1, cols["unit"][1]) > max(x0, cols["unit"][0])), None) or next((t for t, x0, x1 in texts if re.fullmatch(r"kg|kgs|pcs?|each|day|days|hrs?|hours?|cnt|pallets?|ltr|litres?|box|nos?|set|mt|m2|ea|bag|diecut", t, I)), None) \
            or next((t for t, x0, x1 in texts for n in rest if n[1] < x0 <= n[2] and n[0] == cells.get("quantity")), None)        # "140 mtr" in the quantity cell
        unit = unit or packed
        if not unit and proof:                 # a column of short words beside the figures, whatever its heading
            unit = next((t for t, x0, x1 in texts if max(cols["description"][1], min(after, default=0) - 9) < x0 < ax - 9 and re.fullmatch(rf"(?!(?:{CODES})$)[A-Za-z]{{2,8}}\.?", t)), None) if "description" in cols else None
        words = [w for w in words if w != unit]
        desc = re.sub(r"^net amount$", "", " ".join(words).strip(), flags=I)
        if hit is not None and (desc or cells or pending):
            it = {key: hit[0], **{k: v for k, v in cells.items() if k != "line_no"}}
            if unit:
                it["unit"] = unit
            if exact or key != "amount" or it.get("quantity") or it.get("unit_price") or re.search(r"[.,]\d\d$|[£€₹$]", hit[4]) or hit[0] >= 10:
                if exact == "gross":        # only tax-inclusive amounts are printed: take the tax back out
                    tax = next((n[0] for n in rest if n[0] and abs(n[0] / (hit[0] - n[0] or 1) * 100 - (h.get("tax_percent") or 0)) < 0.3), None)
                    it["amount"] = round(hit[0] - tax if tax else hit[0] / (1 + (h.get("tax_percent") or 0) / 100), 2)
                    it["tax_amount"], it["tax_percent"] = round(hit[0] - it["amount"], 2), h.get("tax_percent")
                _reconcile(it, [n[0] for n in rest if not n[3] and n != counter], proven=bool(exact))
                q, p, a = it.get("quantity"), it.get("unit_price"), it.get("amount")
                if q and not unit and (unit := next((t for t, x0, x1 in texts for n in rest if n[1] < x0 <= n[2] and n[0] == q), None)):          # the heading was unknown, the sum shows it
                    it["unit"], desc = unit, " ".join(w for w in words if w != unit)
                if a and not (q or p):             # 0 x 0.00 cannot make an amount: those cells mean something else
                    it.pop("quantity", None), it.pop("unit_price", None)
                off = next((d for d in percents if q and p and a and 0 < d < 100 and abs(q * p * (1 - d / 100) - a) < 0.02), None)
                if off:                                        # 2 x 50.00 less 20% = 80.00
                    percents.remove(off)
                    it["discount_percent"] = off
                if percents:
                    it.setdefault("tax_percent", percents[-1])
                if a and it.get("tax_percent") and "tax_amount" not in it and (t := next((n[0] for n in rest if n[0] and abs(n[0] - a * it["tax_percent"] / 100) < 0.011), None)):
                    it["tax_amount"] = t
                it["description"] = desc if len(re.sub(r"[\W\d]", "", desc)) >= 3 else " ".join([*pending[-3:], desc]).strip()
                it["_row"] = row
                h["_end"], h["_sum"] = row[0].row, h.get("_sum", 0) + hit[0]
                it["unsure"] = it.get("unsure") or any(s.conf < 0.7 and s.x1 < ax - 9 and re.search(r"[^\W\d_]{2}", s.text) for s in row)
                items.append(it)
                pending = []
        elif desc and not re.fullmatch(rf"[\W\d]*(?:{CODES})?[\W\d]*", desc):
            pending.append(desc)
            if items:
                items[-1].setdefault("_more", []).append(desc)
    out = []
    counted = [re.match(rf"{n}[.)]*\s+(?=\S)", it["description"]) for n, it in enumerate(items, 1)]
    if sum(map(bool, counted)) >= (1 if "line_no" in cols else 2) and sum(map(bool, counted)) >= len(items) / 2:       # "1 Pipe", "2 Valve": row numbers
        for it, m in zip(items, counted):
            it["description"] = it["description"][m.end():] if m else it["description"]
    alone = Counter((s.page, s.cell) for i in items for s in i["_row"][-1:])
    for it in items:
        more = it.pop("_more", [])
        end = it.pop("_row")[-1]
        if end.cell and alone[end.page, end.cell] == 1 and (whole := _cell_text([s for s in texts_in if s.page == end.page and s.cell == end.cell and s.text.strip() != it.get("unit")], end)):
            it["description"] = whole
        elif more and len(it["description"]) < 60:
            it["description"] = " ".join([it["description"], *more[:2]]).strip()
        gross = it.pop("gross", None)
        if it.get("amount") is None and gross is not None:
            it["amount"] = gross
        if re.fullmatch(r"(?:sub|grand|net|item|items|line|goods|bill)?\W*totals?\W*", it["description"], I):
            continue
        if "line_no" in it:
            del it["line_no"]
        out.append({"line_no": str(len(out) + 1), **it})
    return out


TIMES = re.compile(rf"(?P<text>.{{3,120}}?)[\s:,\-–]+(?P<q>\d+(?:\.\d+)?)\s*(?P<unit>[A-Za-z]{{1,8}}\.?)?\s*(?:x|×|\*|@)\s*(?:{CUR}\s*)?(?P<p>\d[\d,.]*)(?:\s*(?:/-|each|per \w+))?\s*(?:=|–|-|:|\s)\s*(?:{CUR}\s*)?(?P<a>\d[\d,.]*)(?:\s*/-)?", I)


def _written_out(rows):
    """No table at all: "Garden work: 3 days x Rs 900.00 = Rs 2,700.00". The sum proves each line."""
    out = []
    for r in rows:
        m = TIMES.fullmatch(" ".join(s.text for s in r).strip())
        if m and None not in (q := amount(m["q"]), p := amount(m["p"].rstrip(".,")), a := amount(m["a"].rstrip(".,"))) and abs(q * p - a) < 0.02:
            out.append({"line_no": str(len(out) + 1), "description": m["text"], "quantity": q, "unit_price": p, "amount": a} | ({"unit": m["unit"]} if m["unit"] else {}))
    return out


def _tidy(items):
    """What stands in a description but is none: the row's own number or letter, and the HSN or SAC code."""
    marks = [re.match(r"\(?(\d{1,2}|[a-z]|[ivx]{1,4})[.)]+\s+(?=\S)", i["description"], I) for i in items]
    for i, m in zip(items, marks if sum(map(bool, marks)) * 2 > len(items) else [None] * len(items)):
        i["description"] = i["description"][m.end():] if m else i["description"]
        if c := re.search(r"\s*\(?\b(?:HSN|SAC)(?:/SAC)?(?: code)?\s*[:\-]?\s*(\d{4,8})\b\)?(?:\s*GST\b(?:\s*[\d.]+\s*%)?)?", i["description"], I):
            i.setdefault("hsn_code", c[1])
            i["description"] = (i["description"][:c.start()] + i["description"][c.end():]).strip()
    return items


def _charges_above_total(rows, target):
    """No usable table heading: walk up from the total and accept the listed charges only if they add up to it exactly."""
    times = re.compile(r"\W*(\d+(?:\.\d+)?)\s*[x×@*]\s*[£€₹$]?\s*([\d.,]+)", I)              # a till prints "2 x 980.00" under the name
    for i, row in enumerate(rows):
        goal = next((s for s in row if amount(s.text) == target), None)
        if not goal:
            continue
        items, left = [], target
        for n in reversed(range(max(0, i - 40), i)):
            r = rows[n]
            hit = next((s for s in r if abs(s.x1 - goal.x1) < 12 and amount(s.text)), None)
            text = " ".join(s.text for s in r if s is not hit and s.x0 < goal.x0)
            texts, nums = _tokens([s for s in r if s is not hit and s.x0 < goal.x0])
            if hit and n and (m := times.fullmatch(text)) and abs(float(m[1]) * (amount(m[2]) or 0) - amount(hit.text)) < 0.02:
                text = " ".join(s.text for s in rows[n - 1] if s.x0 < goal.x0)
                texts, nums = [(text, 0, 0)], [(float(m[1]), 0, 0, False), (amount(m[2]), 0, 0, False)]
            if r[0].page != goal.page or not hit or not re.search(r"[^\W\d_]{3}", text) or STOP.match(text) or re.search(r"\b[csi]gst\b|\bround(?:ed|ing)? ?off\b", text, I):
                continue
            items.append({"description": text, "amount": amount(hit.text)})
            _reconcile(items[-1], [n[0] for n in nums if not n[3]], proven=True)
            if q := items[-1].get("quantity"):
                unit = next((t for t in texts for n in nums if n[2] == t[1] and n[0] == q and t[1]), None)
                items[-1] |= {"description": " ".join(t[0] for t in texts if t is not unit)} | ({"unit": unit[0]} if unit else {})
            left = round(left - items[-1]["amount"], 2)
            if left <= 0:
                break
        if left == 0 and items:
            return [{"line_no": str(n), **it} for n, it in enumerate(reversed(items), 1)]
    return []


def _reconcile(it, numbers, proven=False):
    """Use quantity x price = amount to put the numbers of a row in the right cells."""
    a = it.get("amount")
    q, p = it.get("quantity"), it.get("unit_price")
    if a is None:
        if q and p:
            it["amount"] = round(q * p, 2)
        return
    fits = lambda q, p: q and p and abs(q * p - a) <= max(0.011, 0.0006 * abs(a))
    if fits(q, p):
        return
    for i, x in enumerate(numbers):
        for y in numbers[i + 1:]:
            if fits(x, y):
                it["quantity"], it["unit_price"] = (y, x) if "quantity" in it and it["quantity"] == y or it.get("unit_price") == x or y == 1 != x and "quantity" not in it else (x, y)
                return
    if not proven and q and p and abs(q * p) > 0 and 0.02 < abs(a / (q * p)) < 0.3:
        it["tax_amount"], it["amount"] = a, round(q * p, 2)       # the cell taken as amount was the tax
    elif q and p is None:
        it["unit_price"] = round(a / q, 4)
        it["unsure"] = it.get("unsure") or abs(q * round(a / q, 2) - a) > 0.02        # 1312 x 0.2378: "1" and "312.00" read as one number
    elif p and q is None and abs(a / p - round(a / p, 2)) < 1e-6:
        it["quantity"] = round(a / p, 2)


def _explain_prices(items, text):
    """Mark rows whose price is per 100 or 1000, or in another currency, so that they are not reported as wrong."""
    rates = {float(r) for r in re.findall(r"exchange rate[^\n]*?(\d+\.\d{3,6})\b", text, I)}
    ratio = lambda i: i["amount"] / (i["quantity"] * i["unit_price"])
    odd = [i for i in items if i.get("quantity") and i.get("unit_price") and i.get("amount")
           and "discount_percent" not in i and abs(ratio(i) - 1) > 0.005]
    for i in odd:
        r = ratio(i)
        if any(abs(r * per - 1) < 0.005 for per in (100, 1000)):
            i["price_basis"] = "per 1000" if r < 0.005 else "per 100"
        elif any(min(abs(r / x - 1), abs(r * x - 1)) < 0.005 for x in rates) or sum(abs(ratio(o) / r - 1) < 0.005 for o in odd) > 1:
            i["price_basis"] = "in another currency"       # a printed rate, or the same factor on several rows


# ------------------------------------------------------------------ entry point
TYPES = [("CREDIT_NOTE", r"\bcredit note\b"), ("DEBIT_NOTE", r"\bdebit note\b"), ("PROFORMA_INVOICE", r"\bpro-?\s?forma\b"),
         ("INVOICE", r"\binvoice\b|i n v o i c e|\bbill to\b|चालान|बीजक|बिल|इनवॉइस"), ("CASH_MEMO", r"cash\s*memo|cash / credit|नगद|credit memo"),
         ("PURCHASE_ORDER", r"\bpurchase order\b"), ("DELIVERY_NOTE", r"\bdelivery note\b"), ("RECEIPT", r"\breceipt\b|रसीद"),
         ("STATEMENT", r"\bstatement\b"), ("QUOTATION", r"\bquotation\b")]


def extract(pages: list[Page], pages_skipped: bool = False) -> Found:
    f = Found()
    rows = layout(pages)
    f.text = "\n".join("  ".join(s.text for s in r) for r in rows)
    if not rows:
        return f
    # Several invoices scanned into one file: keep the first, report how many there are.
    first, starts = None, []
    for p in dict.fromkeys(r[0].page for r in rows):
        own = [r for r in rows if r[0].page == p]
        for i, r in enumerate(own):
            for s in r:
                s.row = i
        n = _labelled(own[:len(own) // 2 + 1], INVOICE_NO, _id, 3, veto=r"original|against|account|a/c|ref")
        if n and n[0][0] < 2 and any(sc >= 3 for w, pt in TOTAL for sc, *_ in _label_amounts(own, pt, w)):
            if first is None:
                first = n[0][1]
                seen = {first}
            elif n[0][1] not in seen and first not in " ".join(s.text for r in own for s in r):
                seen.add(n[0][1])
                starts.append(p)
    f.documents = 1 + len(starts)
    if starts:
        rows = [r for r in rows if r[0].page < starts[0]]
        f.notes.append(("_document", "multiple_invoices_in_file", "critical", f"found={f.documents}, returned the first only"))
    pages_of = {p: [" ".join(s.text for s in r) for r in rows if r[0].page == p] for p in dict.fromkeys(r[0].page for r in rows)}
    figures = {p: sorted(MONEY.findall(" ".join(t))) for p, t in pages_of.items()}
    copies = {q for p in pages_of for q in pages_of if p < q and figures[p] and figures[p] == figures[q] and 3 * len({*pages_of[p]} & {*pages_of[q]}) > 2 * len(pages_of[q])}
    rows = [r for r in rows if r[0].page not in copies]              # "Duplicate for transporter": the same bill once more
    for i, r in enumerate(rows):
        for s in r:
            s.row = i
    f.text = "\n".join("  ".join(s.text for s in r) for r in rows)
    h, conf = f.header, f.conf
    hd = _header_row(rows)
    body = [r[0].row for r in _body(rows, *hd[1:]) if any(re.search(r"\d[.,]\d\d\b", s.text) for s in r) or sum(amount(s.text) is not None for s in r) > 1] if hd else []
    table = range(hd[1], max(body) + 1) if body else ()
    n = _invoice_number(rows, table or (range(hd[1], len(rows)) if hd else ()))
    if n:
        h["invoice_number"], conf["invoice_number"] = n[1], min(0.99, (1.0 if n[0] < 1.5 else 0.85) * n[2].conf)
    _dates(rows, h, conf, hd and hd[1])
    _parties(rows, h, conf, table, hd[1] if hd else 0)
    _totals(rows, h, conf, f.notes, pages_skipped, range(hd[1], hd[1] + hd[2]) if hd else ())
    _totals_from_rows(rows, h, conf)
    if conf.get("tax_amount", 0) > 0.9:
        _gst_parts(h)
    _references(rows, f.text, h, conf)
    f.items = _line_items(rows, h)
    proof = _product([_tokens(r) for r in rows])          # rows that say quantity x price = amount: none of them may be missing
    adds_up = lambda: any(abs(sum(i.get("amount") or 0 for i in f.items) - t) < 0.05 for t in row_sums(h, f.text))
    if proof and len(proof[1]) > len(f.items) and not adds_up() and (by_sums := _heading_by_sums(rows)):
        again = _line_items(rows, h, by_sums)
        if len(again) > len(f.items):
            f.items, f.rescued = again, True
        if len(f.items) < len(proof[1]):
            f.notes.append(("line_items", "items_missing", "critical", f"{len(proof[1])} rows add up on the page, {len(f.items)} were read"))
    if _ledger(rows, h.pop("_end", None), h.pop("_sum", 0), h, conf):
        f.items = _line_items(rows, h)
        h.pop("_end", None), h.pop("_sum", None)
    charges = h.pop("_charges", [])
    goal = h.get("subtotal") or h.get("total_amount")
    if goal and not any(abs(sum(i.get("amount") or 0 for i in f.items) - t) < 0.05 for t in row_sums(h, f.text)):
        summed = sum(i.get("amount") or 0 for i in f.items)
        extra = [{"line_no": str(len(f.items) + n), "description": t, "amount": v} for n, (t, v) in enumerate(charges, 1)]
        written = _written_out(rows)
        # "Add: service fee 500" below the table and no tax: one more line of the bill
        f.items = f.items + extra if extra and any(abs(summed + sum(v for _, v in charges) - t) < 0.05 for t in row_sums(h, f.text)) else written if any(abs(sum(i["amount"] for i in written) - t) < 0.05 for t in row_sums(h, f.text)) else _charges_above_total(rows, goal) or f.items
    _tidy(f.items)
    if h.get("total_amount") is None and f.items and not pages_skipped:          # no label we know: the figure below the rows that is their sum
        s = round(sum(i.get("amount") or 0 for i in f.items), 2)
        seen = [q for r in rows[hd[1] + 1 if hd else 0:] for q in r if s > 0 and amount(q.text) is not None and abs(amount(q.text) - s - (h.get("round_off") or 0)) < 0.011]
        if len(seen) > (len(f.items) == 1):
            h |= {"total_amount": amount(seen[-1].text), "subtotal": s, "tax_amount": 0.0}
            conf |= {"total_amount": 0.85, "subtotal": 0.85, "tax_amount": 0.7}
    if h.get("total_amount") and h.get("subtotal") is None and abs(sum(i.get("amount") or 0 for i in f.items) + (h.get("round_off") or 0) - h["total_amount"]) < 0.02:
        h["subtotal"], h["tax_amount"] = round(h["total_amount"] - (h.get("round_off") or 0), 2), 0.0       # the rows already make up the total: no tax was added
        conf |= {"subtotal": 0.85, "tax_amount": 0.85, "total_amount": max(conf["total_amount"], 0.93)}
    _explain_prices(f.items, f.text)

    top = "\n".join("  ".join(s.text for s in r) for r in rows[:max(12, len(rows) // 2)])
    # The title: the largest line that says little more than the type itself. Any mention will do only without one.
    titles = [(s.h, -s.row, k) for r in rows for s in r if s.page == rows[0][0].page for k, p in TYPES
              if (m := re.search(p, s.text, I)) and len(m[0]) > 0.55 * len(s.text)]
    kind = max(titles)[2] if titles else next((k for k, p in TYPES if re.search(p, top, I)), None) or next((k for k, p in TYPES if re.search(p, f.text, I)), None)
    if kind in ("PURCHASE_ORDER", "DELIVERY_NOTE", "STATEMENT", "QUOTATION") and h.get("total_amount") and re.search(r"\binvoice\b", top, I):
        kind = "INVOICE"          # "Purchase Order" is then a label on an invoice, not its title
    h["document_type"], conf["document_type"] = kind or "OTHER", 0.9 if kind else 0.4
    near_total = " ".join(" ".join(s.text for s in r) for r in rows if re.search(r"total|amount|due|payable", " ".join(s.text for s in r), I))
    cur = currency_of(near_total) or (None if DEVANAGARI.search(f.text) else currency_of(f.text))         # one "£" in a Hindi bill is a misread figure
    guess = cur is None
    if guess:
        cur = ("INR" if h.get("vendor_gstin") or re.search(r"\d\s?/-|\brupees\b|\+91\b|\b(?:Thane|Mumbai|Delhi|India|Maharashtra)\b", f.text, I) or DEVANAGARI.search(f.text)
               else "GBP" if re.search(r"sort code|\bVAT\b", f.text, I)
               else "INR" if re.search(r"[A-Z][a-z]{2,}[ ,-]+[1-9]\d{5}\b", f.text) else None)         # a town and its PIN code
    h["currency"], conf["currency"] = cur, 0.62 if guess else 0.95
    vat = h.get("vendor_tax_id") or ""
    h["vendor_country"] = ("IN" if h.get("vendor_gstin") or cur == "INR" else vat[:2] if re.match(r"[A-Z]{2}\d", vat)
                           else (h.get("vendor_iban") or "")[:2] or ("GB" if h.get("vendor_sort_code") or uk_vat_ok(vat) else None))
    h["document_direction"] = "VENDOR_TO_CUSTOMER" if kind in ("INVOICE", "CASH_MEMO", "PROFORMA_INVOICE", "CREDIT_NOTE", "RECEIPT") else None
    for name, rx in (("Mob", r"\bmob(?:ile)?\b\.?\s*:?\s*(\+?[\d /-]{10,28}\d)"), ("Tel", r"\b(?:tel|telephone|phone)\b\.?\s*:?\s*(\+?[\d ()]{9,18}\d)"),
                     ("Email", r"([\w.+-]+@[\w-]+\.[\w.]+\w)"), ("PAN No.", r"\bPAN\b\D{0,8}([A-Z]{5}\d{4}[A-Z])\b"),
                     ("Drug Lic. No.", r"drug lic\.?\s*no\.?\s*:?\s*([^\n]{6,60})"), ("Vehicle No.", r"\b(?:truck|vehicle)\s*no\.?\s*:?\s*([A-Z]{2}[ \d A-Z]{6,12}\d)"),
                     ("LR No.", r"\bLR\.?\s*no\.?\s*:?\s*([\d,/ ]{3,20}\d)"), ("SWIFT/BIC", r"\b(?:swift|bic)\b[^A-Z\n]{0,3}(?:code)?[\s:.]*([A-Z]{6}[A-Z0-9]{2,5})\b"),
                     ("Company Reg No", r"\bcompany (?:reg(?:istration)?\.? )?(?:no|number)\b\.?\s*:?\s*(\d{6,9})")):
        m = re.search(rx, f.text, I if name != "PAN No." else 0)
        if m:
            f.extra.append((name, re.sub(r"\s+", " ", m[1]).strip()))
    for i in f.items:
        for k in ("discount_percent", "price_basis", *(k for k in i if k[0].isupper())):
            if k in i:
                f.extra.append((f"Line {i['line_no']} {k.replace('_', ' ')}", str(i[k])))
    for k in ("cgst", "sgst", "igst"):
        if h.get(f"{k}_amount"):
            r = re.search(rf"(?:{GST[k]})[^\d\n%]{{0,12}}(\d\d?(?:\.\d+)?)[ .]*%", f.text, I)       # also "CGST ...9...%", written on a dotted line
            rate = float(r[1]) if r else (h.get("tax_percent") or 0) / (1 if k == "igst" else 2) or None
            f.taxes.append({"type": k.upper(), "rate": rate, "amount": h[f"{k}_amount"]})
    for i in f.items if h.get("gst_type") else ():
        rate, tax = i.get("tax_percent"), i.get("tax_amount")
        if rate and rate == h.get("tax_percent"):              # the whole GST rate, not one half of it
            i["gst_rate"] = rate
            for k, n in (("igst", 1),) if h["gst_type"] == "IGST" else (("cgst", 2), ("sgst", 2)):
                i[f"{k}_rate"], i[f"{k}_amount"] = rate / n, round(tax / n, 2) if tax else None
    if not f.taxes and h.get("tax_amount") is not None and h.get("tax_percent"):
        f.taxes.append({"type": "GST" if h.get("vendor_gstin") else "VAT", "rate": h["tax_percent"], "taxable_amount": h.get("subtotal"), "amount": h["tax_amount"]})
    f.languages = [l for l, rx in (("en", r"[A-Za-z]{3}"), ("hi", DEVANAGARI.pattern)) if re.search(rx, f.text)]
    m = re.search(r"(?:in words|rs\.?|rupees|inr)\s*[:.]*\s*[:.]?\s*([A-Za-z][A-Za-z\s-]{8,140}?)\bonly\b", f.text, I)
    if m and h.get("total_amount") and (w := words_to_number(m[1])) and abs(w - h["total_amount"]) >= 1:
        f.notes.append(("invoice_header.total_amount", "amount_in_words_mismatch", "warning", f"words={w}, figures={h['total_amount']}"))
    return f
