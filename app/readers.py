"""Turn a page into positioned words: straight from the PDF when it holds real text, else by OCR."""
import re
import statistics
from dataclasses import dataclass, field

import numpy as np
import pymupdf

from .config import settings

pymupdf.TOOLS.mupdf_display_errors(False)
DEVANAGARI = re.compile(r"[\u0900-\u097f]")


@dataclass(slots=True)
class Word:
    x0: float
    y0: float
    x1: float
    y1: float
    text: str
    conf: float = 1.0


@dataclass
class Page:
    number: int
    width: float
    height: float
    source: str = "blank"  # text | text_layer | ocr | blank
    words: list[Word] = field(default_factory=list)
    conf: float = 1.0      # mean word confidence, weighted by length
    weak: float = 0.0      # share of OCR lines that look unreliable (handwriting, stamps)
    down: list[tuple] = field(default_factory=list)      # ruled lines (x, y0, y1): the borders between table columns
    across: list[tuple] = field(default_factory=list)    # ruled lines (y, x0, x1): the borders between table rows


def open_document(path) -> pymupdf.Document:
    return pymupdf.open(path)


def _good_text(text: str) -> bool:
    """False for empty, symbol-soup or wrongly-encoded text (e.g. legacy Hindi fonts)."""
    chars = [c for c in text if not c.isspace()]
    if len(chars) < 50:
        return False
    odd = sum(1 for c in chars if c == "\ufffd" or 0xE000 <= ord(c) <= 0xF8FF or ord(c) < 32
              or 0xA1 <= ord(c) <= 0xBF and c not in "£¥§°·«»®©±²³¹ºª¼½¾")
    tokens = re.findall(r"[A-Za-z]{3,}", text)
    vowels = sum(1 for t in tokens if re.search(r"[aeiouyAEIOUY]", t))
    if DEVANAGARI.search(text) and len(re.findall(r"[\u0100-\u02af]", text)) >= 3:       # "दɘ नांक": the font's letter table is broken
        return False
    legacy = tokens and vowels / len(tokens) < 0.6 and not DEVANAGARI.search(text)
    return odd / len(chars) < 0.08 and not legacy


def classify(page: pymupdf.Page) -> str:
    """text | text_layer | scan | blank"""
    text = page.get_text("text")
    area = abs(page.rect.width * page.rect.height) or 1
    cover = max((abs(pymupdf.Rect(i["bbox"]).intersect(page.rect).get_area()) / area
                 for i in page.get_image_info()), default=0)
    chars = len(re.sub(r"\s", "", text))
    if cover > 0.6:
        return "text_layer" if chars >= 200 and _good_text(text) else "scan"
    if chars >= 50:
        return "text" if _good_text(text) else "scan"
    drawn = cover > 0.02 or len(page.get_drawings()) > 40
    return "text" if chars >= 8 and not drawn else "scan" if drawn else "blank"


def _ruled(page: pymupdf.Page) -> tuple[list, list]:
    """Straight lines drawn on the page, down and across. A thin box is a line too; an outlined box is four."""
    down, across = [], []
    for d in page.get_drawings():
        for kind, *p in d["items"]:
            if kind not in ("re", "l"):
                continue
            r = (pymupdf.Rect(p[0]) if kind == "re" else pymupdf.Rect(p[0], p[1])) * page.rotation_matrix
            w, h = abs(r.x1 - r.x0), abs(r.y1 - r.y0)
            if w < 2 < h:
                down.append(((r.x0 + r.x1) / 2, r.y0, r.y1))
            elif h < 2 < w:
                across.append(((r.y0 + r.y1) / 2, r.x0, r.x1))
            elif kind == "re" and "s" in d["type"]:
                down += [(r.x0, r.y0, r.y1), (r.x1, r.y0, r.y1)]
                across += [(r.y0, r.x0, r.x1), (r.y1, r.x0, r.x1)]
    return (down, across) if len(down) + len(across) < 5000 else ([], [])         # more than that is a drawing, not a table


def read_text(page: pymupdf.Page, number: int, source: str) -> Page:
    m = page.rotation_matrix
    words = []
    for x0, y0, x1, y1, t, *_ in page.get_text("words"):
        r = pymupdf.Rect(x0, y0, x1, y1) * m
        t = t.replace("\u00ad", "-").replace("\u2212", "-").replace("\ufb01", "fi").strip()
        t = re.sub(r"([\u093e-\u094c])\1+", r"\1", t)          # PDFs printed by a browser store some Hindi vowel signs twice
        if t:
            words.append(Word(r.x0, r.y0, r.x1, r.y1, t))
    # Drop vertical margin text: it lands in the middle of unrelated rows.
    side = [w for w in words if len(w.text) > 3 and (w.x1 - w.x0) < 0.2 * len(w.text) * min(w.y1 - w.y0, 12) and w.y1 - w.y0 > 1.5 * (w.x1 - w.x0)]
    if side:
        words = [w for w in words if not any(w.x0 >= v.x0 - 1 and w.x1 <= v.x1 + 1 for v in side)]
    down, across = _ruled(page) if source == "text" else ([], [])
    return Page(number, page.rect.width, page.rect.height, source, words, down=down, across=across)


def render(page: pymupdf.Page, max_side: int) -> np.ndarray:
    zoom = min(max_side / max(page.rect.width, page.rect.height), 4)
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
    return np.frombuffer(pix.samples, np.uint8).reshape(pix.h, pix.w, pix.n)[:, :, :3].copy()


# ---------------------------------------------------------------- OCR (loaded on first use)
_engines: dict[str, object] = {}


def _engine(lang: str):
    if lang not in _engines:
        from rapidocr import LangRec, ModelType, OCRVersion, RapidOCR
        params = {"Global.log_level": "error", "Global.text_score": 0.0,
                  "EngineConfig.onnxruntime.intra_op_num_threads": 4,
                  "EngineConfig.onnxruntime.use_cuda": settings.use_cuda}
        if lang == "hi":
            settings.model_dir.mkdir(parents=True, exist_ok=True)
            params |= {"Rec.lang_type": LangRec.DEVANAGARI, "Rec.ocr_version": OCRVersion.PPOCRV5,
                       "Rec.model_type": ModelType.MOBILE,
                       "Global.model_root_dir": str(settings.model_dir)}
        _engines[lang] = RapidOCR(params=params)
    return _engines[lang]


def _crop(img: np.ndarray, box: np.ndarray) -> np.ndarray:
    import cv2
    w = int(max(np.linalg.norm(box[0] - box[1]), np.linalg.norm(box[3] - box[2])))
    h = int(max(np.linalg.norm(box[0] - box[3]), np.linalg.norm(box[1] - box[2])))
    dst = np.float32([[0, 0], [w, 0], [w, h], [0, h]])
    return cv2.warpPerspective(img, cv2.getPerspectiveTransform(np.float32(box), dst), (max(w, 1), max(h, 1)),
                               borderMode=cv2.BORDER_REPLICATE)


def _read_hindi(img, boxes, texts, scores):
    """Re-read doubtful lines with the Devanagari model and keep it only where it clearly wins.
    If one line is Hindi, all lines are checked: the Latin model misreads short Hindi words confidently, or returns nothing."""
    def read(i, page_is_hindi):
        if scores[i] >= 0.6 and re.fullmatch(r"[\d\s.,/:₹-]+", texts[i]):
            return False
        crop = _crop(img, np.asarray(boxes[i]))
        r = _engine("hi")(crop[:, :, ::-1], use_det=False, use_cls=False, use_rec=True) if min(crop.shape[:2]) >= 8 else None
        if not r or not r.txts:
            return False
        t, s = r.txts[0], float(r.scores[0])
        found, letters = len(DEVANAGARI.findall(t)), len(re.sub(r"[^\w\u0900-\u097f]|\d", "", t))
        if found >= 2 and (found >= 0.4 * letters and s > max(0.6, scores[i] - 0.05) or page_is_hindi and s > 0.85):
            texts[i], scores[i] = t, s
            return True
        return False

    sure = [i for i, s in enumerate(scores) if s >= 0.88]
    if not any([read(i, False) for i, s in enumerate(scores) if s < 0.88]):
        return
    centres = [np.mean(b, axis=0) for b in boxes]
    lost = _engine("latin")(img[:, :, ::-1], use_det=True, use_cls=False, use_rec=False).boxes       # RapidOCR drops lines it reads as ""
    for box in lost if lost is not None else ():
        if min(np.abs(np.mean(box, axis=0) - c).max() for c in centres) > 8:
            sure.append(len(boxes))
            boxes.append(box), texts.append(""), scores.append(0.0)
    for i in sure:
        read(i, True)


_CELL = r"(?:[₹£€$]?\d[\d,]*\.\d\d|\d\d?(?:\.\d+)?%|[A-Z]{3,5})"


def unglue(text: str) -> str:
    """Cells of a tight table read as one word: "391.0018%IGST70.38461.38". Money ends after two decimals."""
    return re.sub(rf"(?<!\S){_CELL}{{2,}}(?!\S)", lambda m: " ".join(re.findall(_CELL, m[0])) if m[0].count(".") > 1 else m[0], text)


def ocr_page(page: pymupdf.Page, number: int, known: list[Word] = ()) -> Page:
    """OCR a page. Words already known are painted over first, so only text inside logos and pictures is read."""
    img = render(page, settings.ocr_max_side)
    scale = page.rect.width / img.shape[1]
    for w in known:
        x0, y0, x1, y1 = (max(0, int(v / scale)) for v in (w.x0 - 1, w.y0 - 1, w.x1 + 1, w.y1 + 1))
        img[y0:y1, x0:x1] = 255
    out = Page(number, page.rect.width, page.rect.height, "ocr")
    r = _engine("latin")(img[:, :, ::-1], use_det=True, use_cls=True, use_rec=True)       # RapidOCR remembers flags between calls: pass all
    if r.boxes is None or not len(r.boxes):
        out.source, out.conf = "blank", 0.0
        return out
    boxes, texts, scores = list(r.boxes), list(r.txts), [float(s) for s in r.scores]
    _read_hindi(img, boxes, texts, scores)
    keep = [i for i, s in enumerate(scores) if s >= 0.3 and re.search(r"[^\W_]", texts[i])]       # a lone "_" is a drawn line
    boxes, texts, scores = ([v[i] for i in keep] for v in (boxes, texts, scores))
    if not boxes:
        out.source, out.conf = "blank", 0.0
        return out

    # Straighten: rotate box centres by the page's median text angle so rows line up.
    angles = [np.arctan2(b[1][1] - b[0][1], b[1][0] - b[0][0]) for b in boxes
              if np.linalg.norm(np.subtract(b[1], b[0])) > 80]
    a = -statistics.median(angles) if angles else 0.0
    rot = np.array([[np.cos(a), -np.sin(a)], [np.sin(a), np.cos(a)]])
    for box, text, score in zip(boxes, texts, scores):
        pts = np.asarray(box, float) @ rot.T * scale
        x0, y0, x1, y1 = pts[:, 0].min(), (pts[0, 1] + pts[1, 1]) / 2, pts[:, 0].max(), (pts[2, 1] + pts[3, 1]) / 2
        text = unglue(text)
        unit = (x1 - x0) / max(len(text), 1)
        for m in re.finditer(r"\S+", text):
            out.words.append(Word(x0 + m.start() * unit, y0, x0 + m.end() * unit, y1, m.group(), score))
    out.conf = float(np.average(scores, weights=[len(t) + 1 for t in texts]))
    out.weak = sum(s < 0.8 for s in scores) / len(scores)
    return out
