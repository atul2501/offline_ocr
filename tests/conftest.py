"""Test settings. They must be in the environment before app is imported, because worker processes read them too."""
import os
import tempfile

_dir = tempfile.TemporaryDirectory(prefix="ocr-tests-")
os.environ |= {"DATA_DIR": f"{_dir.name}/data", "LOG_DIR": f"{_dir.name}/logs", "API_KEY": "test-key-0123456789", "TEXT_WORKERS": "1",
               "ALLOWED_HOSTS": "testserver", "MAX_PAGES": "4", "RETENTION_DAYS": "30", "MAX_UPLOAD_MB": "50", "OWN_COMPANIES": "",
               "OWN_TAX_IDS": "", "VLM_ENABLED": "false"}
