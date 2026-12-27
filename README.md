# Offline document OCR

Upload an invoice, bill or receipt as PDF, JPG or PNG and get its data as JSON: vendor, customer, number, dates, items, tax and total.
It reads digital, scanned and handwritten documents in English and Hindi, from any supplier, without templates.

- **Private:** everything runs on your own computer. The internet is needed only once, to install. No cloud, no database, no Ollama.
- **API** with a key, for other programs. Each result can be read once.
- **Dashboard** in the browser: upload files, watch them being read, see the PDF and its JSON side by side. Files are kept for 30 days.
- **Light:** the AI model for handwriting needs about 2.5 GB of memory, so a Mac with 8 GB or a graphics card with 4 GB is enough. Without a
  card it is slow.

## How a file is read

Every page goes to the fastest reader that can handle it. Only the first 4 pages are read.

| Type | How | Time on an M1 Mac | Correct fields in our tests |
|---|---|---|---|
| Digital or plain text PDF | The text is taken straight from the PDF | under 1 s | 100% (49 real files) |
| Printed scan or photo | OCR, English and Hindi | 1-3 s a page | 96% (4 real files) |
| Handwritten | OCR, then a small AI model (Qwen3.5 2B) | 10-35 s | 93%, Hindi 75% (few files) |

1. General rules find the fields by their labels, their place on the page and the sums, so an unknown supplier works too.
2. The sums are checked: quantity x price = amount, items + tax = total.
3. The AI model steps in by itself when a scan does not add up, when the total, number or date is missing, or when a word in a row was hard
   to read. If the total of a digital bill cannot be found, it looks at that one too.
4. The result is `completed`, or `needs_review` with the reason. Values are never corrected silently.

The numbers come from a small set of documents, and a new layout can score lower. Check names on poor scans: if the sums are right,
a misread letter is not noticed.

## Set up and run

Copy this folder to the computer, open a terminal in it and run one command:

| Computer | Command | Needs |
|---|---|---|
| Mac | `./run.sh deploy` | Apple Silicon (M1 or newer), macOS 15 or newer, 4 GB of disk |
| Linux with an NVIDIA card (4 GB) | `./run.sh deploy` | Ubuntu 22.04 / Debian 12 or newer, driver 525 or newer, 12 GB of disk |
| Windows with an NVIDIA card (4 GB) | `run deploy` (in PowerShell `.\run deploy`) | [Git for Windows](https://git-scm.com/download/win), driver 525 or newer, 7 GB of disk |
| Linux or Windows without a card | the same | 8 GB of memory, 4 GB of disk. See [Without a graphics card](#without-a-graphics-card) |

It brings its own Python, installs the packages, finds the graphics card, downloads the models, makes `.env` with a new API key and starts
the service. This needs the internet once; afterwards everything works offline. A bar shows how far it is:

```
[###############..........]  62%  4:10  Downloading the models
```

The details go to `logs/deploy.log`. If the internet breaks, run the same command again: it goes on where it stopped.

The script makes the folders `.tools`, `models` and `logs` itself. If your computer asks for them or says `cannot create directory`, make
them by hand in the project folder and run deploy again:

```powershell
mkdir .tools, models, logs -Force       # Windows, PowerShell
```

```bash
mkdir -p .tools models logs             # Mac, Linux, Git Bash
```

The other commands (on Windows `run start` and so on):

| Command | |
|---|---|
| `./run.sh deploy` | First time, and again after an update of the code |
| `./run.sh start` | Start in the background. Deploys first if that was never done |
| `./run.sh stop` / `./run.sh restart` | A file that is being read is read again after the next start |
| `./run.sh status` / `./run.sh logs` | Is it running? / Follow the log |

Then put your company names into `.env` (`OWN_COMPANIES`) and run `./run.sh restart`. `.env` is not part of the code: to keep the same
API key and settings on another computer, copy it yourself. Copying `models/` too saves the 2 GB download. Do not copy `.venv`, `data` or
`logs`: `data` holds the invoices.

Fully tested on a Mac. On a Windows PC with an NVIDIA card the installation worked; reading files there is not tested yet, and neither is Linux.

With a card the handwriting model runs on it and OCR on the processor, so that 4 GB are enough. With more memory OCR can use the card
as well. After each deploy: `uv pip uninstall onnxruntime`, `uv pip install "onnxruntime-gpu[cuda,cudnn]"`, and `USE_CUDA=true` in `.env`.

To see the service in the terminal instead: `./run.sh stop`, then `.venv/bin/python -m app.main`; Ctrl+C stops it.

### Without a graphics card

A graphics card is not needed. Only the handwriting model uses it; everything else always runs on the processor (CPU). `deploy` sees by itself
whether there is a card and installs the right version. On a Mac (M1 or newer) the graphics chip is built in and used without any setting.

| Type | With graphics (M1 Mac) | Processor only (same Mac) |
|---|---|---|
| Digital or plain text PDF | under 1 s | the same |
| Printed scan or photo | about 2 s a page | the same |
| Handwritten | about 30 s | about 70 s |

Measured with one handwritten bill; another processor can be faster or slower. The processor is enough when most files are digital or scanned.
Handwritten bills are read one after the other, so for many of them a card is worth it.

Settings in `.env`, followed by a `restart`:

| Setting | Use it when |
|---|---|
| `VLM_GPU_LAYERS=0` | There is a card, but it should stay free: handwriting runs on the processor |
| `VLM_ENABLED=false` | There are no handwritten files: difficult scans go to `needs_review` without the slow step |

A smaller model is faster and a little less accurate, see `VLM_MODEL` under [Settings](#settings-env).

### API key

Other programs need this key to use the API. It is in the file `.env`, in the line `API_KEY=`. **You do not have to make it yourself:** when the
line is empty, `deploy`, `start` and `restart` fill in a new one.

| | Mac, Linux | Windows (PowerShell or Command Prompt) |
|---|---|---|
| See your key | `grep '^API_KEY' .env` | `findstr /b API_KEY .env` |
| Make a key yourself | `openssl rand -hex 32` | `.venv\Scripts\python -c "import secrets; print(secrets.token_hex(32))"` |
| Open the file to paste it | `nano .env` | `notepad .env` |
| Use the new key | `./run.sh restart` | `.\run restart` |

The line then looks like this, without spaces: `API_KEY=paste-the-key-here`. A key needs at least 16 letters or numbers; if it is shorter, the script
says "Add your API key". After a change the old key stops working, so put the new one into every program that uses the API.
Give it only to people who may use the API, and never put `.env` on GitHub.

## Dashboard

The dashboard opens in your browser by itself (<http://127.0.0.1:8000>) and has no password. When the service stops,
the dashboard tab then closes too, or says that the service has stopped if your browser does not let a page close itself.

It updates by itself and shows when the service started and how long it has been running (hh:mm), and

- on top how many files are **done**, are being **read now** and are **waiting**, with their ticket numbers. Every file gets the next number
  when it arrives (`#12`), like at a counter. The same number is in the queues and in the list, and the search finds it
- the three queues (digital text, OCR, handwriting): what is being read now, for how long, and what is waiting
- every file with its status, pages read, time and confidence. **View PDF + JSON** opens both side by side in a popup
- the live log of all files. The search box filters the files and the log

**Upload files** takes one or many files; you can also drop them anywhere on the page. **Clear** deletes finished files, the live log,
or the models held in memory. Deleted files cannot be brought back, also not through the API.

## API

Every call needs the header `X-API-Key` with the key from `.env`.

```bash
KEY=your-key
curl -H "X-API-Key: $KEY" -F "file=@invoice.pdf" http://127.0.0.1:8000/api/v1/invoices
# {"id": "...", ...}
curl -H "X-API-Key: $KEY" http://127.0.0.1:8000/api/v1/invoices/ID
```

| Call | Answer |
|---|---|
| `POST /api/v1/invoices` | `202` and an id |
| `GET /api/v1/invoices/{id}` | `202` while it is being read, then the JSON **once**, then `410` |
| `GET /api/v1/invoices/{id}/pdf` | The PDF, once |
| `GET /health` | Service status, no key needed |

Looking at a document in the dashboard does not use up the API read. Files and results are deleted after 30 days.

**A whole folder:** `.venv/bin/python scripts/batch.py FOLDER` sends every file and prints a summary.
Add `--out DIR` to save the JSON files.

## Reading the result

- `status`: `completed`, or `needs_review` when a person should look at it.
- `metadata.flags`: why. For example `amount_in_words_mismatch` or `total_not_on_pages_read`.
- `confidence`: how sure the service is of each main field. This is not the same as measured accuracy.
- `metadata.pages_read` and `pages_total`: only the first 4 pages are read. If the total is printed later, `total_amount` is `null`.
- A file that holds several invoices returns the first one, with the flag `multiple_invoices_in_file`.

## Settings (`.env`)

| Setting | Meaning |
|---|---|
| `API_KEY` | The key for the API. Required |
| `OWN_COMPANIES` | Your own company names, comma separated. They are read as the customer, never as the vendor |
| `OWN_TAX_IDS` | Your own VAT or GST numbers |
| `OPEN_DASHBOARD` | `false`: do not open the browser at the start, for example on a server |
| `RETENTION_DAYS`, `MAX_PAGES`, `MAX_UPLOAD_MB` | 30, 4 and 50 |
| `VLM_MODEL`, `VLM_MMPROJ` | The handwriting model. For the faster, slightly less accurate one run `scripts/download_models.py 0.8b` and copy the two lines it prints |

## Safety

The dashboard shows bank details, and can upload and delete, without asking for a password. So the service only answers on this computer.
To open it to other computers you must change both `HOST` and `ALLOWED_HOSTS`. Do that only on a network where everyone may
see every invoice.

## Accuracy test

`.venv/bin/python -m eval.run FOLDER -v` compares the results with the answer keys in `eval/truth/`.

`samples/` holds 40 fictional bills, from company invoices to a tea stall slip: digital, plain text, scanned and handwritten. Git ignores them;
`.venv/bin/python -m eval.make_samples samples` creates them again (needs Google Chrome).

`.venv/bin/python -m eval.random_bills [COUNT] [SEED] [-v]` makes up digital bills with random labels and layouts, reads them and prints the score.
Use a new `SEED` for bills the rules have never seen. `--keep FOLDER` keeps the PDFs. 200 bills take about 20 s.

The dashboard shows the latest score.

## Remove everything

Python, packages, models, settings, logs and documents are all inside the project folder. Stop the service, then delete the folder.

**This also deletes every uploaded invoice, every result and your API key. They cannot be brought back.** To keep the documents, copy `data`
to another place first.

Open a terminal in the project folder. The last line uses the folder's name, `offline_ocr` after a `git clone`.

Mac, Linux:

```bash
./run.sh stop
cd ..
rm -rf offline_ocr
```

Windows, PowerShell:

```powershell
.\run stop
cd ..
Remove-Item offline_ocr -Recurse -Force
```

Windows, Command Prompt:

```bat
run stop
cd ..
rmdir /s /q offline_ocr
```

If Windows says that a file is in use, close every window that is open in the folder and try again. Git for Windows is a program of its own:
if you installed it only for this, remove it under Settings > Apps.

**Only free the disk space** and keep the documents and settings: stop the service and delete `.tools`, `.venv` and `models`.
`./run.sh deploy` brings them back.

## Licence note

PyMuPDF, which reads the PDFs, is AGPL. Selling this service or offering it to outside users may need a commercial licence from Artifex.
