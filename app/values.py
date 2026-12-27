"""Parsing and checksum helpers for amounts, dates and tax or bank ids."""
import re
from datetime import date
from difflib import SequenceMatcher

DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
MONTHS = {m: i + 1 for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split())}
MONTHS |= {"जनवरी": 1, "फरवरी": 2, "मार्च": 3, "अप्रैल": 4, "मई": 5, "जून": 6, "जुलाई": 7, "अगस्त": 8,
           "सितंबर": 9, "अक्टूबर": 10, "नवंबर": 11, "दिसंबर": 12}
SYMBOLS = {"£": "GBP", "€": "EUR", "₹": "INR", "$": "USD", "zł": "PLN"}
DOLLARS = {"CA": "CAD", "C": "CAD", "S": "SGD", "A": "AUD", "AU": "AUD", "HK": "HKD", "NZ": "NZD", "US": "USD"}
CODES = "GBP|EUR|USD|INR|PLN|AED|CAD|AUD|CHF|JPY|CNY|SGD|HKD|NZD|SAR|SEK|NOK|DKK|CZK|ZAR"
CUR = rf"(?:£|€|₹|¥|(?:{'|'.join(DOLLARS)})?\$|zł|Rs\.?|{CODES})"
# 1,234.56 | 6,72,000.00 | 1.234,56 | 1 823,32 | 1234 | (12.00)
NUM = r"\d{1,3}(?:[ \u00a0]\d{3})+[.,]\d{1,4}|\d{1,3}(?:[.,]\d{2,3})+(?:[.,]\d{1,4})?|\d+(?:[.,]\d{1,4})?"
AMOUNT = re.compile(rf"^[-(]?\s*{CUR}?\s*[-(]?\s*({NUM})\s*(?:/-|/=)?\)?\s*-?\s*{CUR}?$", re.I)


def amount(text: str) -> float | None:
    t = text.translate(DIGITS).strip().strip("|:*=").strip()
    t = re.sub(r"^([\d,]{2,})[1Il|]-$", r"\1/-", t)           # "7287/-" with the slash read as a 1
    m = AMOUNT.match(t)
    if not m or re.match(r"\d\d?\.\d\d?\.(?:19|20)\d\d\b", t):          # 04.06.2026 is a day
        return None
    n = re.sub(r"[ \u00a0]", "", m.group(1))
    seps = [c for c in n if c in ".,"]
    if seps:
        last = max(n.rfind("."), n.rfind(","))
        tail = len(n) - last - 1
        if len(set(seps)) == 1 and tail == 3 and (len(seps) > 1 or seps[0] == ","):
            n = re.sub(r"[.,]", "", n)               # 1,234  1.234.567
        else:
            n = re.sub(r"[.,]", "", n[:last]) + "." + n[last + 1:]
    try:
        v = float(n)
    except ValueError:
        return None
    negative = t.startswith(("-", "(")) or t.endswith("-") and not t.endswith("/-") or re.match(rf"^{CUR}\s*-", t)
    return -v if negative else v


def adjustments(text: str) -> list[tuple[str, float]]:
    """(label, amount) printed between the item rows and the total: a discount counts below zero, freight and the like above."""
    out = []
    for line in text.splitlines():
        cells = [c for c in line.split("  ") if c.strip()]
        for label, value in zip(cells, cells[1:] + [""]):
            off = re.search(r"discount|rebate", label, re.I)
            if not off and not re.search(r"freight|carriage|insurance|packing|postage|shipping|forwarding|handling|delivery ch|courier|transport|cartage|hamali|loading", label, re.I):
                continue
            v = amount(value) if value == cells[-1] else None
            if v is None and (m := re.search(r"(?<=\s)-?\d[\d,]*\.\d\d$", label)):
                v, label = amount(m[0]), label[:m.start()]
            if v:
                out.append((label.strip(" :-"), -abs(v) if off else v))
    return out


def row_sums(h: dict, text: str) -> list[float]:
    """What the item rows may add up to: the subtotal, the total, or either before a printed discount or freight."""
    extra = [v for _, v in adjustments(text)]
    return [round(t - e, 2) for t in (h.get("subtotal"), h.get("total_amount")) if t is not None for e in (0, *extra, sum(extra))]


def currency_of(text: str) -> str | None:
    if m := re.search(rf"\b({'|'.join(DOLLARS)})\$", text):
        return DOLLARS[m[1]]
    if "$" in text and (m := re.search(r"\b(CAD|AUD|SGD|HKD|NZD)\b", text)):
        return m[1]
    for s, c in SYMBOLS.items():
        if s in text:
            return c
    m = re.search(rf"\b({CODES})\b", text)
    return m.group(1) if m else "INR" if re.search(r"\bRs\b\.?|रु", text) else None


_SEP = r"\s*[-/. |]\s*"
DATE = re.compile(
    rf"(?<!\d)(?:(?P<y1>20\d\d)[-/.](?P<m1>\d\d?)[-/.](?P<d1>\d\d?)"
    rf"|(?P<d2>\d\d?)(?:\s*(?:st|nd|rd|th))?{_SEP}(?P<b2>[A-Za-z]{{3,9}}|[\u0900-\u097f]{{2,9}})\.?,?{_SEP}(?P<y2>20\d\d|\d\d)"
    rf"|(?P<b3>[A-Za-z]{{3,9}})\.?\s+(?P<d3>\d\d?)(?:st|nd|rd|th)?,?\s+(?P<y3>20\d\d)"
    rf"|(?P<d4>\d\d?)\s*[-/.|]\s*(?P<m4>\d\d?)\s*[-/.|]\s*(?P<y4>20\d\d|\d\d))(?!\d)")


def find_date(text: str, month_first: bool = False) -> str | None:
    for m in DATE.finditer(text.translate(DIGITS)):
        g = m.groupdict()
        try:
            if g["y1"]:
                y, mo, d = int(g["y1"]), int(g["m1"]), int(g["d1"])
            elif g["y2"]:
                y, mo, d = int(g["y2"]), MONTHS.get(g["b2"][:3].lower()) or MONTHS.get(g["b2"]), int(g["d2"])
            elif g["y3"]:
                y, mo, d = int(g["y3"]), MONTHS.get(g["b3"][:3].lower()), int(g["d3"])
            else:
                y, mo, d = int(g["y4"]), int(g["m4"]), int(g["d4"])
                if mo > 12 or month_first and d <= 12:
                    mo, d = d, mo
            if mo:
                return date(y + 2000 if y < 100 else y, mo, d).isoformat()
        except ValueError:
            continue
    return None


def repair_handwritten_date(text: str) -> str | None:
    """'3112126' is how OCR sees 3/12/26: each slash looks like a 1. Used only beside a date label."""
    t = re.sub(r"\D", "", text.translate(DIGITS))
    found = set()
    for day, month in ((1, 1), (1, 2), (2, 1), (2, 2)):
        if m := re.fullmatch(rf"(\d{{{day}}})1(\d{{{month}}})1(2\d)", t):
            try:
                found.add(date(2000 + int(m[3]), int(m[2]), int(m[1])).isoformat())
            except ValueError:
                pass
    return found.pop() if len(found) == 1 else None       # two readings possible: say nothing


def iban_ok(s: str) -> bool:
    s = re.sub(r"\s", "", s).upper()
    if not re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{11,30}", s):
        return False
    return int("".join(str(int(c, 36)) for c in s[4:] + s[:4])) % 97 == 1


_GST = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
GSTIN = re.compile(r"\d{2}[A-Z]{5}\d{4}[A-Z][A-Z0-9]Z[A-Z0-9]")


_TO_DIGIT, _TO_LETTER = str.maketrans("OQDILZSGB", "000112568"), str.maketrans("0125689", "OIZSGBP")


def gstins(text: str) -> list[str]:
    """GST numbers in a text. OCR mixes up O and 0, I and 1, S and 5: the fixed pattern says what each place holds, the check digit proves it."""
    text = text.replace(" ", "")
    if found := GSTIN.findall(text):
        return found
    for m in re.finditer(r"(?=([0-9A-Z]{15})(?![0-9A-Z]))", text):
        s = m[1]
        head = s[:2].translate(_TO_DIGIT) + s[2:7].translate(_TO_LETTER) + s[7:11].translate(_TO_DIGIT) + s[11].translate(_TO_LETTER)
        ends = [{c, c.translate(_TO_DIGIT), c.translate(_TO_LETTER)} for c in (s[12], s[14])]
        good = {g for a in ends[0] for b in ends[1] if gstin_ok(g := head + a + "Z" + b)} if s[13] in "Z27" else set()
        if len(good) == 1:
            return list(good)
    return []


def gstin_ok(s: str) -> bool:
    if not GSTIN.fullmatch(s):
        return False
    total = 0
    for i, c in enumerate(s[:14]):
        p = _GST.index(c) * (1 + i % 2)
        total += p // 36 + p % 36
    return _GST[(36 - total % 36) % 36] == s[14]


def uk_vat_ok(s: str) -> bool:
    d = re.sub(r"\D", "", s)
    if len(d) != 9:
        return False
    t = sum(int(c) * w for c, w in zip(d[:7], range(8, 1, -1))) + int(d[7:])
    return t % 97 == 0 or (t + 55) % 97 == 0


_WORDS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
    "seventeen eighteen nineteen".split())}
_WORDS |= {w: 10 * i for i, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split(), 2)}
_WORDS["fourty"] = 40
_SCALE = {"thousand": 1000, "lakh": 100_000, "lakhs": 100_000, "lac": 100_000, "crore": 10_000_000, "million": 1_000_000}


def _spelling(w: str) -> str:
    """'eiight' -> 'eight'. Left alone when no number word, or two of them, are equally close."""
    a, b = sorted(((SequenceMatcher(None, w, k).ratio(), k) for k in (*_WORDS, *_SCALE, "hundred")), reverse=True)[:2]
    return a[1] if len(w) > 3 and a[0] >= 0.8 and a[0] > b[0] else w


_FILLER = {"and", "only", "rupees", "rs", "inr", "pounds", "gbp", "in", "words", "amount", "total", "sterling"}


def words_to_number(text: str) -> int | None:
    """'Six lakh Seventy-Two Thousand only' -> 672000. None when a word is unknown (better silent than wrong)."""
    text = re.split(r"\b(?:paise|paisa|pence|cents?|point)\b", text.lower())[0]
    total = cur = hits = 0
    for w in re.findall(r"[a-z]+", text):
        if w not in _WORDS and w not in _SCALE and w not in _FILLER and w != "hundred":
            w = _spelling(w)
        if w in _WORDS:
            cur += _WORDS[w]
            hits += 1
        elif w == "hundred":
            cur = (cur or 1) * 100
            hits += 1
        elif w in _SCALE:
            total += (cur or 1) * _SCALE[w]
            cur = 0
            hits += 1
        elif w not in _FILLER:
            return None
    return total + cur if hits >= 2 else None
