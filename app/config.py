"""All settings, read from .env (see .env.example)."""
import os
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

# ONNX Runtime reports usage to Microsoft unless this is set before it loads. Documents stay private: nothing leaves this machine.
os.environ["ORT_DISABLE_TELEMETRY"] = "1"

ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")

    api_key: str = ""
    host: str = "127.0.0.1"
    port: int = 8000
    # The dashboard has no login, so only these host names are answered. "*" switches the check off.
    allowed_hosts: str = "127.0.0.1,localhost"

    open_dashboard: bool = True       # open the dashboard in the browser when the service starts

    data_dir: Path = ROOT / "data"
    log_dir: Path = ROOT / "logs"
    model_dir: Path = ROOT / "models"
    retention_days: int = 30
    max_upload_mb: int = 50
    max_pages: int = 4

    # Your own company names, comma separated. They are never picked as the vendor.
    own_companies: str = ""
    own_tax_ids: str = ""     # your own VAT or GST numbers, so they are never taken for the vendor's

    text_workers: int = max(1, (os.cpu_count() or 4) // 2)
    ocr_max_side: int = 1800
    use_cuda: bool = False

    vlm_enabled: bool = True
    vlm_model: str = "qwen3.5-2b-q4_k_m.gguf"
    vlm_mmproj: str = "qwen3.5-2b-mmproj.gguf"
    vlm_gpu_layers: int = -1
    vlm_context: int = 6144
    vlm_max_tokens: int = 1400
    vlm_max_side: int = 1280
    idle_seconds: int = 300

    @property
    def own_names(self) -> list[str]:
        return [n.strip() for n in self.own_companies.split(",") if n.strip()]


settings = Settings()
