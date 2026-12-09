from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.engine import URL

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
    # Public-demo protections (see app/demo.py). All off unless DEMO_MODE is set; each can be overridden.
    demo_mode: bool = False
    demo_reset_hours: int = 12           # wipe and re-seed the shared workspace this often (0 = never)
    demo_autoseed: bool = True           # load the sample runs on startup when the database is empty
    max_input_chars: int = 0             # per run; 0 = built-in limit
    max_upload_bytes: int = 0            # per file; 0 = built-in limit
    rate_limit_per_minute: int = 0       # write requests per client; 0 = off
    rate_limit_per_hour: int = 0
    llm_daily_call_cap: int = 0          # AI calls per UTC day, then the rules engine takes over; 0 = unlimited
    trusted_proxy_hops: int = 0          # reverse proxies in front of the app (read the client IP from X-Forwarded-For)


def _normalise_db_url(url: str) -> str:
    if url.startswith("postgres://"):
        return url.replace("postgres://", "postgresql+psycopg2://", 1)
    if url.startswith("postgresql://"):
        return url.replace("postgresql://", "postgresql+psycopg2://", 1)
    return url


def _database_url() -> str:
    """DATABASE_URL if set, else Postgres built from its parts, else a local SQLite file.

    The parts form (POSTGRES_HOST, POSTGRES_USER, POSTGRES_PASSWORD, ...) is what `docker compose` uses, so a password
    never has to be written inside a URL, and special characters in it are escaped correctly."""
    url = os.getenv("DATABASE_URL")
    if url:
        return _normalise_db_url(url)
    host = os.getenv("POSTGRES_HOST")
    if host:
        password = os.getenv("POSTGRES_PASSWORD")
        if not password:
            raise ValueError("POSTGRES_HOST is set but POSTGRES_PASSWORD is not. Choose a database password (see .env.example).")
        return URL.create("postgresql+psycopg2", username=os.getenv("POSTGRES_USER") or "handoff", password=password,
                          host=host, port=_int("POSTGRES_PORT", 5432),
                          database=os.getenv("POSTGRES_DB") or "handoff").render_as_string(hide_password=False)
    return f"sqlite:///{BASE_DIR / 'handoff.db'}"


def _flag(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    return default if value in (None, "") else value.strip().lower() in ("1", "true", "yes", "on")


def _int(name: str, default: int) -> int:
    value = os.getenv(name)
    return default if value in (None, "") else int(value)


def load_settings() -> Settings:
    demo = _flag("DEMO_MODE")
    hour = os.getenv("DAILY_REPORT_HOUR_UTC")
    return Settings(
        database_url=_database_url(),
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
        demo_mode=demo,
        demo_reset_hours=max(0, _int("DEMO_RESET_HOURS", 12)),
        demo_autoseed=_flag("DEMO_AUTOSEED", True),
        max_input_chars=max(0, _int("MAX_INPUT_CHARS", 20_000 if demo else 0)),
        max_upload_bytes=max(0, _int("MAX_UPLOAD_BYTES", 1_048_576 if demo else 0)),
        rate_limit_per_minute=max(0, _int("RATE_LIMIT_PER_MINUTE", 15 if demo else 0)),
        rate_limit_per_hour=max(0, _int("RATE_LIMIT_PER_HOUR", 120 if demo else 0)),
        llm_daily_call_cap=max(0, _int("LLM_DAILY_CALL_CAP", 50 if demo else 0)),
        trusted_proxy_hops=max(0, _int("TRUSTED_PROXY_HOPS", 0)),
    )


def load_workflows(path: Path) -> dict[str, dict]:
    with open(path, encoding="utf-8") as f:
        return json.load(f)["workflows"]
