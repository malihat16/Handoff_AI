"""Mailbox intake, tested against an in-memory IMAP server (no network)."""
import imaplib
from dataclasses import replace
from email.message import EmailMessage

import pytest
from conftest import BASE_SETTINGS, FAKE_PASSWORD, SAMPLES, make_client

from app.mailbox import message_body, message_to_jobs

MAIL = dict(imap_host="imap.test", imap_user="ops@example.com", imap_password=FAKE_PASSWORD)


class FakeIMAP:
    """Just enough of imaplib.IMAP4 for the poller."""

    instances: list["FakeIMAP"] = []

    def __init__(self, messages: dict[int, bytes], fail_login: bool = False):
        self.messages, self.fail_login = messages, fail_login
        self.seen: set[int] = set()
        self.search_args: tuple = ()
        self.logged_out = False
        FakeIMAP.instances.append(self)

    def login(self, user, password):
        if self.fail_login:
            raise imaplib.IMAP4.error("[AUTHENTICATIONFAILED] Invalid credentials (Failure)")
        assert (user, password) == ("ops@example.com", FAKE_PASSWORD)

    def select(self, folder):
        return "OK", [b"1"]

    def uid(self, command, *args):
        if command == "SEARCH":
            self.search_args = args
            return "OK", [b" ".join(str(u).encode() for u in self.messages if u not in self.seen)]
        if command == "FETCH":
            uid = int(args[0])
            assert "PEEK" in args[1]                       # reading must not mark mail as read
            return "OK", [(f"{uid} (BODY[] {{1}}".encode(), self.messages[uid]), b")"]
        if command == "STORE":
            self.seen.add(int(args[0]))
            return "OK", []
        raise AssertionError(command)

    def logout(self):
        self.logged_out = True


def plain(subject="Quote for 20 users", sender='"Jo Lee" <jo@example.com>', body="Hi, could you send pricing for 20 users?") -> bytes:
    m = EmailMessage()
    m["From"], m["To"], m["Subject"], m["Message-ID"] = sender, "ops@example.com", subject, f"<{subject}@x>"
    m.set_content(body)
    return m.as_bytes()


def with_pdf(pdf_name: str, filename="invoice.pdf") -> bytes:
    m = EmailMessage()
    m["From"], m["To"], m["Subject"], m["Message-ID"] = "billing@palm.example", "ops@example.com", "Invoice attached", f"<{pdf_name}@x>"
    m.set_content("Please find our invoice attached.")
    m.add_attachment((SAMPLES / "pdf" / pdf_name).read_bytes(), maintype="application", subtype="pdf", filename=filename)
    return m.as_bytes()


def client_with(messages: dict[int, bytes], **kw):
    box = FakeIMAP(messages, **kw)
    return make_client(settings=MAIL, imap_factory=lambda _s: box), box


def test_unconfigured_mailbox_reports_it_and_refuses_to_poll():
    with make_client() as c:
        assert c.get("/api/mailbox").json()["configured"] is False
        assert c.post("/api/mailbox/poll").status_code == 409


def test_new_mail_becomes_runs_and_is_marked_read():
    c, box = client_with({1: plain(), 2: with_pdf("palm_logistics_invoice.pdf")})
    if True:   # no `with`: the lifespan (and its background poller) stays off so each test polls by hand
        out = c.post("/api/mailbox/poll").json()
        assert out["result"] == {"seen": 2, "runs": 2, "duplicates": 0, "skipped": 0}
        runs = {r["workflow"]: r for r in c.get("/api/runs").json()}
        assert runs["email_to_crm"]["headline"]["subtitle"].startswith("Jo Lee")
        assert runs["invoice_to_approval"]["status"] == "awaiting_approval"      # 3,780 is above the threshold
        assert box.seen == {1, 2} and box.logged_out
        assert box.search_args[1:3] == ("UNSEEN", "SINCE")                          # never reads old mail
        assert c.get("/api/data/contacts").json()[0]["email"] == "jo@example.com"
        status = c.get("/api/mailbox").json()
        assert status["imported_total"] == 2 and status["last_error"] is None and len(status["recent"]) == 2
        assert c.post("/api/mailbox/poll").json()["result"]["seen"] == 0           # nothing left unread


def test_scanned_pdf_attachment_goes_through_ocr():
    import shutil
    if shutil.which("tesseract") is None:
        pytest.skip("tesseract not installed")
    c, _ = client_with({1: with_pdf("palm_logistics_scanned.pdf", "scan.pdf")})
    if True:   # no `with`: the lifespan (and its background poller) stays off so each test polls by hand
        assert c.post("/api/mailbox/poll").json()["result"]["runs"] == 1
        assert c.get("/api/data/invoices").json()[0]["invoice_number"] == "PL-2026-0456"


def test_the_same_mail_twice_is_a_duplicate_not_a_second_run():
    c, _ = client_with({1: plain(), 2: plain()})                 # same content delivered twice
    if True:   # no `with`: the lifespan (and its background poller) stays off so each test polls by hand
        assert c.post("/api/mailbox/poll").json()["result"] == {"seen": 2, "runs": 1, "duplicates": 1, "skipped": 0}
        assert len(c.get("/api/runs").json()) == 1


def test_unusable_mail_is_reported_and_not_retried_forever():
    broken = EmailMessage()
    broken["From"], broken["Subject"], broken["Message-ID"] = "x@y.co", "Invoice", "<broken@x>"
    broken.set_content("see attachment")
    broken.add_attachment(b"this is not a pdf", maintype="application", subtype="pdf", filename="bad.pdf")
    c, box = client_with({1: broken.as_bytes()})
    if True:   # no `with`: the lifespan (and its background poller) stays off so each test polls by hand
        out = c.post("/api/mailbox/poll").json()
        assert out["result"]["skipped"] == 1 and box.seen == {1}
        recent = out["status"]["recent"][0]
        assert recent["ok"] is False and recent["outcome"].startswith("skipped")


def test_login_failure_gives_a_gmail_hint_and_keeps_mail_unread():
    c, box = client_with({1: plain()}, fail_login=True)
    if True:   # no `with`: the lifespan (and its background poller) stays off so each test polls by hand
        r = c.post("/api/mailbox/poll")
        assert r.status_code == 502 and "app password" in r.json()["detail"]
        assert box.seen == set() and "app password" in c.get("/api/mailbox").json()["last_error"]


def test_only_max_per_poll_messages_are_taken():
    c, box = client_with({i: plain(subject=f"hello {i}") for i in range(1, 6)})
    c2 = make_client(settings={**MAIL, "imap_max_per_poll": 2}, imap_factory=lambda _s: box)
    if True:
        assert c2.post("/api/mailbox/poll").json()["result"]["seen"] == 2


def test_html_only_mail_is_converted_to_text():
    m = EmailMessage()
    m["From"], m["Subject"] = "a@b.co", "html"
    m.set_content("<html><body><p>Hello <b>team</b></p><script>x()</script><p>Need a quote</p></body></html>", subtype="html")
    assert message_body(m) == "Hello team\nNeed a quote"
    (workflow, text, _), = message_to_jobs(m)
    assert workflow == "email_to_crm" and "Subject: html" in text and "Need a quote" in text


def test_the_background_poller_imports_mail_on_its_own():
    import time

    box = FakeIMAP({1: plain()})
    with make_client(settings={**MAIL, "imap_poll_seconds": 15}, imap_factory=lambda _s: box) as c:
        for _ in range(40):
            if c.get("/api/mailbox").json()["imported_total"]:
                break
            time.sleep(0.1)
        assert c.get("/api/mailbox").json()["imported_total"] == 1
        assert box.seen == {1}
