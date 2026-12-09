"""Mailbox intake: turn new e-mail in an IMAP inbox (Gmail, Outlook, anything with IMAP) into runs.

How a message is routed:
  * has a PDF attachment      -> one `invoice_to_approval` run per PDF (scanned PDFs are read with OCR)
  * anything else             -> one `email_to_crm` run from the sender, subject and body

Safety rules: only unread mail from the last IMAP_LOOKBACK_DAYS days is considered, at most
IMAP_MAX_PER_POLL messages are taken per check, and a message is marked as read only after Handoff
has dealt with it, so a crash never loses mail. Mail is fetched with BODY.PEEK so nothing changes
until then.
"""
from __future__ import annotations

import imaplib
import logging
import re
import threading
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email import message_from_bytes, policy
from email.message import EmailMessage
from email.utils import parseaddr
from html import unescape
from typing import Any, Callable

from .engine import EngineError
from .ingest import extract_text

log = logging.getLogger("handoff.mailbox")

EMAIL_WORKFLOW = "email_to_crm"
INVOICE_WORKFLOW = "invoice_to_approval"
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
MAX_BODY_CHARS = 20_000


@dataclass(frozen=True)
class MailSettings:
    host: str | None = None
    port: int = 993
    user: str | None = None
    password: str | None = None
    folder: str = "INBOX"
    poll_seconds: int = 60
    lookback_days: int = 2
    max_per_poll: int = 25
    use_ssl: bool = True

    @property
    def configured(self) -> bool:
        return bool(self.host and self.user and self.password)


def _imap_date(day: datetime) -> str:
    return f"{day.day:02d}-{MONTHS[day.month - 1]}-{day.year}"


def _html_to_text(html: str) -> str:
    html = re.sub(r"(?is)<(script|style).*?</\1>", " ", html)
    html = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>|</li>", "\n", html)
    text = unescape(re.sub(r"<[^>]+>", " ", html))
    return "\n".join(" ".join(line.split()) for line in text.splitlines() if line.strip())


def message_body(msg: EmailMessage) -> str:
    part = msg.get_body(preferencelist=("plain",))
    if part is not None:
        return part.get_content().strip()
    part = msg.get_body(preferencelist=("html",))
    return _html_to_text(part.get_content()) if part is not None else ""


def message_to_jobs(msg: EmailMessage) -> list[tuple[str, str, str]]:
    """Return [(workflow, text, source_suffix)] for one parsed message."""
    pdfs = [p for p in msg.iter_attachments()
            if (p.get_filename() or "").lower().endswith(".pdf") or p.get_content_type() == "application/pdf"]
    if pdfs:
        return [(INVOICE_WORKFLOW, extract_text(p.get_filename() or "attachment.pdf", p.get_content()),
                 p.get_filename() or "attachment.pdf") for p in pdfs]
    name, address = parseaddr(str(msg.get("From", "")))
    sender = f'"{name}" <{address}>' if name else address
    text = (f"From: {sender}\nSubject: {msg.get('Subject', '(no subject)')}\n"
            f"Date: {msg.get('Date', '')}\n\n{message_body(msg)[:MAX_BODY_CHARS]}")
    return [(EMAIL_WORKFLOW, text, "")]


class Mailbox:
    def __init__(self, settings: MailSettings, database, engine,
                 imap_factory: Callable[[MailSettings], Any] | None = None):
        self.settings = settings
        self.database = database
        self.engine = engine
        self._factory = imap_factory or self._connect
        self._lock = threading.Lock()
        self.last_checked: datetime | None = None
        self.last_error: str | None = None
        self.imported_total = 0
        self.recent: deque[dict] = deque(maxlen=15)

    # ------------------------------------------------------------------ connection
    @staticmethod
    def _connect(s: MailSettings):
        cls = imaplib.IMAP4_SSL if s.use_ssl else imaplib.IMAP4
        return cls(s.host, s.port, timeout=30)

    def status(self) -> dict[str, Any]:
        s = self.settings
        return {
            "configured": s.configured, "host": s.host, "user": s.user, "folder": s.folder,
            "poll_seconds": s.poll_seconds, "lookback_days": s.lookback_days,
            "last_checked": self.last_checked.isoformat() if self.last_checked else None,
            "last_error": self.last_error, "imported_total": self.imported_total,
            "recent": list(self.recent),
        }

    def _note(self, subject: str, sender: str, outcome: str, ok: bool = True) -> None:
        self.recent.appendleft({"at": datetime.now(timezone.utc).isoformat(), "subject": (subject or "(no subject)")[:120],
                                "from": sender[:120], "outcome": outcome, "ok": ok})

    # ------------------------------------------------------------------ polling
    def poll_once(self) -> dict[str, int]:
        """Check the inbox once. Safe to call from a timer and from the 'Check now' button."""
        counts = {"seen": 0, "runs": 0, "duplicates": 0, "skipped": 0}
        if not self.settings.configured:
            raise EngineError("Mailbox is not configured. Set IMAP_HOST, IMAP_USER and IMAP_PASSWORD.", 409)
        if not self._lock.acquire(blocking=False):
            raise EngineError("A mailbox check is already running", 409)
        conn = None
        try:
            conn = self._factory(self.settings)
            conn.login(self.settings.user, self.settings.password)
            status, _ = conn.select(self.settings.folder)
            if status != "OK":
                raise EngineError(f"Could not open folder '{self.settings.folder}'", 502)
            since = _imap_date(datetime.now(timezone.utc) - timedelta(days=self.settings.lookback_days))
            status, data = conn.uid("SEARCH", None, "UNSEEN", "SINCE", since)
            uids = (data[0] or b"").split() if status == "OK" else []
            for uid in uids[: self.settings.max_per_poll]:
                counts["seen"] += 1
                self._handle(conn, uid, counts)
            self.last_error = None
        except (imaplib.IMAP4.error, OSError, EngineError) as exc:
            self.last_error = _friendly(exc)
            log.warning("Mailbox check failed: %s", self.last_error)
            raise EngineError(self.last_error, 502) from exc
        finally:
            self.last_checked = datetime.now(timezone.utc)
            if conn is not None:
                try:
                    conn.logout()
                except Exception:  # noqa: BLE001 - closing a broken connection must not mask the real error
                    pass
            self._lock.release()
        return counts

    def _handle(self, conn, uid: bytes, counts: dict[str, int]) -> None:
        status, data = conn.uid("FETCH", uid, "(BODY.PEEK[])")
        raw = next((part[1] for part in data or [] if isinstance(part, tuple)), None)
        if status != "OK" or raw is None:
            return                                              # leave unread, try again next time
        msg = message_from_bytes(raw, policy=policy.default)
        subject, sender = str(msg.get("Subject", "")), str(msg.get("From", ""))
        message_id = str(msg.get("Message-ID", uid.decode())).strip()
        try:
            jobs = message_to_jobs(msg)
            outcomes = []
            for workflow, text, suffix in jobs:
                source = f"mail:{message_id}" + (f":{suffix}" if suffix else "")
                with self.database.sessionmaker() as db:
                    run, duplicate = self.engine.submit(db, workflow, text, source[:240])
                counts["duplicates" if duplicate else "runs"] += 1
                outcomes.append(f"{'already run' if duplicate else 'run'} #{run.id} ({run.status.replace('_', ' ')})")
                if not duplicate:
                    self.imported_total += 1
            self._note(subject, sender, ", ".join(outcomes))
        except EngineError as exc:
            # A message Handoff cannot use (unreadable PDF, empty body...) is reported, not retried forever.
            counts["skipped"] += 1
            self._note(subject, sender, f"skipped: {exc}", ok=False)
            log.info("Skipped mail %s: %s", message_id, exc)
        conn.uid("STORE", uid, "+FLAGS", "(\\Seen)")


def _friendly(exc: Exception) -> str:
    text = str(exc)
    low = text.lower()
    if any(k in low for k in ("authenticationfailed", "invalid credentials", "login failed", "authentication failed")):
        return ("The mail server rejected the login. For Gmail use an app password "
                "(Google Account, Security, 2-Step Verification, App passwords), not your normal password.")
    if isinstance(exc, (TimeoutError, OSError)) and not isinstance(exc, imaplib.IMAP4.error):
        return f"Could not reach the mail server ({text or type(exc).__name__}). Check IMAP_HOST and your network."
    return text or type(exc).__name__
