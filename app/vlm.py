"""Small vision model for handwriting, run inside this process (Metal, CUDA or CPU). No server, no network."""
import atexit
import base64
import io
import json
from importlib.util import find_spec

import numpy as np

from .config import settings

_S = {"type": "string"}
_N = {"type": "number"}


def _optional(t):
    return {"anyOf": [t, {"type": "null"}]}


# Short on purpose: every output token costs time. Address, tax id and phone are printed, so OCR supplies those.
# Rows come last, so an answer cut off at the token limit still has a complete header.
SCHEMA = {
    "type": "object",
    "properties": {
        "vendor": _optional(_S), "customer": _optional(_S), "number": _optional(_S), "date": _optional(_S),
        "tax": _optional(_S), "total": _optional(_S),
        "rows": {"type": "array", "items": {
            "type": "object",
            "properties": {"item": _S, "qty": _optional(_S), "rate": _optional(_S), "amount": _optional(_S)},
            "required": ["item", "qty", "rate", "amount"]}},
    },
}
SCHEMA["required"] = list(SCHEMA["properties"])

PROMPT = """Read this bill or invoice. It may be printed or handwritten, in English, Hindi, Marathi or a mix.
Answer with JSON on one line.
- vendor: the business that issued the bill (printed heading).
- customer: the name written on the "M/s", "To" or "Name" line. null if that line is empty.
- number: the bill or invoice number, never a phone number. null if none is written.
- date: the bill date, exactly as written, day/month/year.
- tax: the tax amount in money, null if none. total: the final amount to pay. If a figure is crossed out, use the corrected one.
- rows: one entry per written row of the table, without empty rows and totals. item is the description, qty the quantity.
  Copy the figures as text exactly as written. If the amount is split into Rs. and P. columns, join them: 45 | 60 is "45.60".
  The rate is null when the table has no rate column.
- Write each item in the language and script used on the page, for example Hindi in Devanagari. Do not translate.
- Use null for anything that is not on the page. Never guess."""

_model = None
_silent: list = []


def available() -> bool:
    return settings.vlm_enabled and find_spec("llama_cpp") is not None and all((settings.model_dir / f).is_file() for f in (settings.vlm_model, settings.vlm_mmproj))


def _load():
    global _model
    if _model is None:
        from llama_cpp import Llama, llama_log_callback, mtmd_cpp
        from llama_cpp.llama_chat_format import MTMDChatHandler
        # The image code logs the whole prompt, page text included, unless it is silenced.
        _silent.append(llama_log_callback(lambda *_: None))       # kept alive: native code holds the pointer
        for set_log in (mtmd_cpp.mtmd_log_set, mtmd_cpp.mtmd_helper_log_set):
            set_log(_silent[0], None)
        _model = Llama(model_path=str(settings.model_dir / settings.vlm_model), n_ctx=settings.vlm_context,
                       n_gpu_layers=settings.vlm_gpu_layers, flash_attn=True, verbose=False, seed=1,      # without flash attention
                       # the image encoder runs out of memory
                       chat_handler=MTMDChatHandler(str(settings.model_dir / settings.vlm_mmproj), verbose=False,
                                            use_gpu=settings.vlm_gpu_layers != 0))
        atexit.register(_model.close)          # freeing it later, during interpreter shutdown, aborts
    return _model


def _parse(text: str) -> dict:
    try:
        return json.loads(text)
    except json.JSONDecodeError:          # cut off at the token limit: keep the complete rows
        end = text.rfind("}")
        try:
            return json.loads(text[:end + 1] + "]}") if end > text.find('"rows"') > 0 else {}
        except json.JSONDecodeError:
            return {}


def read(img: np.ndarray) -> dict:
    """RGB page image -> dict shaped like SCHEMA, {} when unreadable. OCR text is not passed on: small models copy its mistakes."""
    from PIL import Image
    buf = io.BytesIO()
    Image.fromarray(img).save(buf, "PNG")
    out = _load().create_chat_completion(
        messages=[{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()}},
            {"type": "text", "text": PROMPT}]}],
        response_format={"type": "json_object", "schema": SCHEMA},
        temperature=0.0, repeat_penalty=1.0, max_tokens=settings.vlm_max_tokens)
    return _parse(out["choices"][0]["message"]["content"] or "")
