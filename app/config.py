from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

try:  # pick up a local .env file; real environment variables always win
    from dotenv import load_dotenv

    load_dotenv(BASE_DIR / ".env", override=False)
except ImportError:  # python-dotenv is optional
    pass


@dataclass(frozen=True)
class Settings:
    database_url: str
    anthropic_api_key: str | None
    llm_model: str
    api_key: str | None
    max_retries: int
    retry_backoff: float
    workflows_path: Path
    daily_report_hour_utc: int | None
    imap_host: str | None = None
    imap_port: int = 993
    imap_user: str | None = None
    imap_password: str | None = None
    imap_folder: str = "INBOX"
    imap_poll_seconds: int = 60
    imap_lookback_days: int = 2
    imap_max_per_poll: int = 25
    imap_ssl: bool = True


def _normalise_db_url(url: str) -> str:
    if url.startswith("postgres://"):
        return url.replace("postgres://", "postgresql+psycopg2://", 1)
    if url.startswith("postgresql://"):
        return url.replace("postgresql://", "postgresql+psycopg2://", 1)
    return url


def load_settings() -> Settings:
    url = os.getenv("DATABASE_URL") or f"sqlite:///{BASE_DIR / 'handoff.db'}"
    hour = os.getenv("DAILY_REPORT_HOUR_UTC")
    return Settings(
        database_url=_normalise_db_url(url),
        anthropic_api_key=os.getenv("ANTHROPIC_API_KEY") or None,
        llm_model=os.getenv("LLM_MODEL", "claude-sonnet-5-5"),
        api_key=os.getenv("API_KEY") or None,
        max_retries=int(os.getenv("MAX_RETRIES", "3")),
        retry_backoff=float(os.getenv("RETRY_BACKOFF_SECONDS", "0.5")),
        workflows_path=Path(os.getenv("WORKFLOWS_PATH", BASE_DIR / "workflows.json")),
        daily_report_hour_utc=int(hour) if hour not in (None, "") else None,
        imap_host=os.getenv("IMAP_HOST") or None,
        imap_port=int(os.getenv("IMAP_PORT", "993")),
        imap_user=os.getenv("IMAP_USER") or None,
        imap_password=os.getenv("IMAP_PASSWORD") or None,
        imap_folder=os.getenv("IMAP_FOLDER", "INBOX"),
        imap_poll_seconds=max(15, int(os.getenv("IMAP_POLL_SECONDS", "60"))),
        imap_lookback_days=max(0, int(os.getenv("IMAP_LOOKBACK_DAYS", "2"))),
        imap_max_per_poll=max(1, int(os.getenv("IMAP_MAX_PER_POLL", "25"))),
        imap_ssl=os.getenv("IMAP_SSL", "true").lower() not in ("0", "false", "no"),
    )


def load_workflows(path: Path) -> dict[str, dict]:
    with open(path, encoding="utf-8") as f:
        return json.load(f)["workflows"]
