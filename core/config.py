"""Configuration for SQLCheck Web (local development and Vercel serverless)."""
from __future__ import annotations

import os
from pathlib import Path

APP_TITLE = "SQLCheck Web"
APP_SUBTITLE = "MySQL Lab Booklet Grader"
APP_VERSION = "2.0.0"

IS_VERCEL = bool(os.environ.get("VERCEL") or os.environ.get("VERCEL_ENV"))
DATABASE_URL = (
    os.environ.get("POSTGRES_URL")
    or os.environ.get("DATABASE_URL")
    or os.environ.get("POSTGRES_PRISMA_URL")
    or ""
).strip()

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path("/tmp/sqlcheck_data") if IS_VERCEL else (BASE_DIR / "data")
DB_PATH = DATA_DIR / "exam_grader.db"
UPLOADS_DIR = DATA_DIR / "uploads"
PROBLEM_UPLOADS_DIR = UPLOADS_DIR / "problems"
BOOKLET_UPLOADS_DIR = UPLOADS_DIR / "booklets"
EXPORTS_DIR = DATA_DIR / "exports"
SAMPLES_DIR = DATA_DIR / "samples"

SUPPORTED_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}
SUPPORTED_PDF_EXTS = {".pdf"}
SUPPORTED_DOC_EXTS = {".docx", ".doc"}
SUPPORTED_PROBLEM_EXTS = SUPPORTED_IMAGE_EXTS | SUPPORTED_PDF_EXTS | SUPPORTED_DOC_EXTS
SUPPORTED_BOOKLET_EXTS = SUPPORTED_IMAGE_EXTS | SUPPORTED_PDF_EXTS

DEFAULT_SETTINGS = {
    "gemini_api_key": os.environ.get("GEMINI_API_KEY", ""),
    "gemini_model": os.environ.get("GEMINI_MODEL", "gemini-3.1-flash-lite"),
    "grading_mode": "hybrid",  # hybrid | offline | ai_only
    "use_sqlite_sandbox": "true",
    "ignore_table_names": "true",
    "passing_percentage": "60",
}

AVAILABLE_GEMINI_MODELS = [
    "gemini-3.1-flash-lite",
    "gemini-3.5-flash-lite",
    "gemini-3.5-flash",
    "gemini-3.7-flash",
    "gemini-3.8-flash",
    "gemini-3.6-flash",
    "gemini-4-hydrogen",
]


def ensure_directories() -> None:
    """Create required writable directories (local or /tmp on Vercel)."""
    for path in (
        DATA_DIR,
        UPLOADS_DIR,
        PROBLEM_UPLOADS_DIR,
        BOOKLET_UPLOADS_DIR,
        EXPORTS_DIR,
        SAMPLES_DIR,
    ):
        path.mkdir(parents=True, exist_ok=True)
