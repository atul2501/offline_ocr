"""Download the models once. After this the service needs no internet.

usage: python scripts/download_models.py          Qwen3.5-2B, 1.9 GB: best on handwriting
       python scripts/download_models.py 0.8b     Qwen3.5-0.8B, 0.7 GB: about 2.5x faster, a little less accurate
"""
import hashlib
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.config import settings  # noqa: E402

HUB = "https://huggingface.co/unsloth/{}/resolve/main/{}"
FILES = {       # size: [(saved as, repository, file, sha256)]
    "2b": [("qwen3.5-2b-q4_k_m.gguf", "Qwen3.5-2B-GGUF", "Qwen3.5-2B-Q4_K_M.gguf", "aaf42c8b7c3cab2bf3d69c355048d4a0ee9973d48f16c731c0520ee914699223"),
           ("qwen3.5-2b-mmproj.gguf", "Qwen3.5-2B-GGUF", "mmproj-F16.gguf", "7035e9cb8d7c6a9681d07eef9a364783e86ea4cd73faab2eabb4f43a101830c7")],
    "0.8b": [("qwen3.5-0.8b-q4_k_m.gguf", "Qwen3.5-0.8B-GGUF", "Qwen3.5-0.8B-Q4_K_M.gguf", "bd258782e35f7f458f8aced1adc053e6e92e89bc735ba3be89d38a06121dc517"),
             ("qwen3.5-0.8b-mmproj.gguf", "Qwen3.5-0.8B-GGUF", "mmproj-F16.gguf", "56e4c6cfe73b0c82e3e82bc518d7591997e61d81f723fc41a586f4fa69ea2453")],
}


def sha256(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def fetch(name: str, repo: str, file: str, want: str):
    target, part = settings.model_dir / name, settings.model_dir / (name + ".part")
    if target.exists() and sha256(target) == want:
        return print(f"{name}: already here")
    done = part.stat().st_size if part.exists() else 0          # go on where a broken download stopped
    ask = urllib.request.Request(HUB.format(repo, file), headers={"Range": f"bytes={done}-"} if done else {})
    with urllib.request.urlopen(ask, timeout=60) as r, part.open("ab" if r.status == 206 else "wb") as out:
        done = out.tell()
        size = done + int(r.headers["Content-Length"])
        while chunk := r.read(1 << 22):
            out.write(chunk)
            done += len(chunk)
            print(f"\r{name}: {100 * done // size}%", end="", flush=True)
    print()
    if sha256(part) != want:
        part.unlink()
        sys.exit(f"{name}: the download is damaged or the file has changed. Run this again.")
    part.replace(target)


if __name__ == "__main__":
    choice = sys.argv[1].lower() if len(sys.argv) > 1 else "2b"
    if choice not in FILES:
        sys.exit(__doc__)
    settings.model_dir.mkdir(parents=True, exist_ok=True)
    from app.readers import _engine
    _engine("latin"), _engine("hi")        # RapidOCR brings the Latin model along and downloads the Hindi one, 8 MB
    print("OCR models: ready")
    for f in FILES[choice]:
        fetch(*f)
    if settings.vlm_model != FILES[choice][0][0]:
        print(f"\nIn .env:\nVLM_MODEL={FILES[choice][0][0]}\nVLM_MMPROJ={FILES[choice][1][0]}")
