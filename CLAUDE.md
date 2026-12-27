# Offline document OCR → JSON

A local service: upload a PDF, JPG or PNG through an API, get JSON in one fixed format. Digital, scanned and handwritten
documents, English and Hindi. No internet, no database, no Ollama, no supplier templates.

## Commands

```bash
./run.sh deploy | start | stop | restart | status | logs   # set up and run in the background (Windows: run.cmd, the same through Git Bash)
.venv/bin/python -m app.main                               # run in the terminal: API and dashboard on http://127.0.0.1:8000
.venv/bin/python -m pytest -q                              # 63 tests, about 4 s, no models needed
.venv/bin/python -m eval.run FOLDER [FOLDER] [--only TEXT] [-v]   # accuracy against eval/truth/, -v lists every miss
.venv/bin/python -m eval.make_hindi FOLDER                 # made-up printed Hindi bills with answer keys
.venv/bin/python -m eval.make_samples samples [TEXT]       # the 40 fictional bills in samples/ with answer keys (needs Google Chrome)
.venv/bin/python -m eval.random_bills [COUNT] [SEED] [-v]  # made-up digital bills with random wording; a new SEED = bills nobody tuned for
.venv/bin/python scripts/batch.py FOLDER [--out DIR]       # a whole folder through the running API
```

Put `VLM_ENABLED=false` in front of a command to test the rules and OCR alone; it is much faster.

## Decisions the owner has made. Do not change them without asking.

- Only the first 4 pages are read (`MAX_PAGES`). A total printed later is `null` with the flag `total_not_on_pages_read`. Never guess it.
- An API read uses up the result (then `410`). Looking at it in the dashboard never does. Everything is deleted after 30 days.
- The dashboard has no login. The API needs `X-API-Key`. That is why the server listens on 127.0.0.1 and checks `ALLOWED_HOSTS`.
- The dashboard can upload and clear. Its write requests must carry `X-Dashboard`, so that other websites in the same browser cannot send them.
- The dashboard opens when the service starts and closes when it stops. A tab can only close itself while it has no history: use
  `history.replaceState`, never `location.hash = ...`.
- Done, reading now and waiting on top. Every file has a ticket number (`ticket` in `meta.json`) that never changes.
- Files on top, live log below. PDF and JSON open side by side in a popup.
- Light models only: under 4 GB of GPU memory. For handwriting, accuracy comes before speed.
- Rules must work for any supplier. Never test for a company name, never write a template for one layout.
- Every key of the JSON format in `app/schema.py` stays, with `null` when the document does not have the value.
- A written value is never silently corrected. If something does not add up, add a flag; `needs_review` follows from it.

## How a document is processed

`app/main.py` stores the upload, `app/jobs.py` runs it, `app/pipeline.py: process()` does the work:

1. `readers.classify` decides per page: `text`, `text_layer` (a scan with usable text), `scan` or `blank`.
2. Text pages: words from PyMuPDF, about 0.03 s. Scans: RapidOCR, 1-3 s. Lines that may be Hindi are read again with the Devanagari model.
3. `extract.extract` turns positioned words into fields: words → rows → segments, then labels with their neighbours,
   table columns, arithmetic and checksums.
   Lines drawn on a page (`Page.down`, `Page.across`) part the cells of tight tables and hold the lines of one description together.
4. Second look with OCR when a scanner's own text does not add up, or the vendor's name is only in a logo.
5. `vlm.read` (Qwen3.5-2B, 10-35 s) only for scans that do not prove themselves (`_proven`: rows add up, number and date found)
   or hold a word OCR was unsure of (`unsure` on a row). In practice that means handwriting. `merge` combines its answer with the OCR:
   when both read the same rows, OCR's figures and codes stay and the model gives the words. Where they differ, the row is flagged `readers_disagree`.
6. `validate.check` adds the flags and the status.

Three lanes, each with its own worker processes: `text` → `ocr` → `vision`. Every document starts in `text`; `process()` returns the
name of the next lane when it needs a model that its lane does not have. So handwriting never holds up scans, and scans never hold up
digital invoices. The `ocr` and `vision` workers are closed when idle to free their memory.

| File | Contents |
|---|---|
| `app/extract.py` | All field rules. Nearly every accuracy fix belongs here |
| `app/values.py` | Amounts, dates, amounts in words, GSTIN / IBAN / VAT checksums |
| `app/readers.py` | PyMuPDF and RapidOCR |
| `app/dashboard.html` | The dashboard: one file, plain JavaScript, polls `/dashboard/live`. Document text is only ever set as text, never as HTML |
| `app/store.py` | `data/<id>/{document.pdf,result.json,meta.json,events.jsonl}`, `data/activity.jsonl` (live log of all files), one-time read, clean-up |
| `app/validate.py` | Checks, flags, status |
| `eval/truth/*.json` | Answer keys, checked by eye. Local only |

## Changing a rule

1. Find the misses with `eval.run ... -v`. Look at the page, then at the rows from `extract.layout(pages)`.
2. Ask why a stranger's invoice would have the same problem, and fix that. If the answer is "only this supplier", leave it.
3. Rerun `pytest` and `eval.run` on all folders. A rule that fixes one supplier easily breaks another, so compare the output for
   every document before and after, not only the score.
4. Type answer keys from the page image, item rows included, never from the program's own output: a copied mistake counts as correct.
5. Run `eval.random_bills 200 SEED` with old seeds (nothing may drop) and with a new one (the honest number). Unknown wording goes into its
   lists first. Labels are only a hint in `extract.py`: quantity x price = amount decides the columns (`_product`), sums decide the total
   (`_ledger`), position decides the customer (`_labelled_blocks`). Prefer such a rule over one more keyword.
6. Report accuracy only from `eval.run` and `eval.random_bills`. "The rows add up" is a consistency check, not accuracy.

## Traps

- RapidOCR remembers `use_det` / `use_cls` / `use_rec` between calls. Always pass all three.
- RapidOCR drops lines whose Latin result is empty. `_read_hindi` fetches those boxes again.
- Python's `\b` and `\w` do not treat Hindi vowel signs as letters. Do not put `\b` around Devanagari, use `[\u0900-\u097f]`.
- `llama-cpp-python` needs `flash_attn=True`, otherwise the image encoder crashes on small GPUs. Its native log prints page text,
  so it is silenced in `vlm._load`. The model must be closed before the interpreter exits.
- `run.sh` installs `requirements.txt` (exact versions) and then `llama-cpp-python` by itself, because each kind of computer needs another
  build. For NVIDIA it must stay 0.3.37: newer versions have no CUDA build, and pip would quietly build one without the card.
- After a change of the packages in `pyproject.toml`, renew the list: `uv pip compile pyproject.toml --extra vlm --universal
  --python-version 3.11 --no-emit-package llama-cpp-python --no-annotate > requirements.txt`
- ONNX Runtime sends usage data to Microsoft by default. `app/config.py` switches that off before it loads: keep `app.config` the first import.
- Workers must end with the server, also after a crash: `_leave_with_server` in `app/jobs.py`.
- Bill books print `CGST ......%` and the rate is written on the dots, so a "number" next to a label may be `9..`. Parse with `values.amount`
  or a strict pattern, never with `float()` on a loose match: one such line made whole documents fail.
- A failed document logs only the error type and `file:line` (`jobs._done`), because the error message can quote the document.
- Do not give the vision model the OCR text as a hint: small models copy its mistakes.
- `extract.Seg.row` is an index into `rows`. If you filter `rows`, renumber.
- Worker processes read `.env` and the environment again. Tests set theirs in `tests/conftest.py`, before the app is imported.

## Privacy

The documents hold bank and customer details. Never commit PDFs, `eval/truth/`, `data/`, `logs/` or `.env` (all in `.gitignore`).
Never write document text to a log. Never send a document or its contents to an online service.
Examples in tests and code comments must be made up.

PyMuPDF is AGPL: selling this or offering it to outside users may need a commercial licence.
