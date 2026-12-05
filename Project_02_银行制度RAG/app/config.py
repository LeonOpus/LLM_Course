"""Runtime settings shared by the HTTP service and index command."""

import os
from pathlib import Path

from .model_client import ModelClient

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
DB_PATH = Path(os.getenv("BANK_DB_PATH", ROOT / ".runtime" / "bank.sqlite3"))
MODEL_URL = os.getenv("BANK_MODEL_URL", "")
MODEL = ModelClient(MODEL_URL) if MODEL_URL else None
