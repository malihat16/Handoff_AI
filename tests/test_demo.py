"""Public-demo protections: rate limits, input caps, the AI budget, mailbox lock-out and the scheduled reset."""
import asyncio
from dataclasses import replace

import pytest
from conftest import BASE_SETTINGS, FAKE_API_KEY, FAKE_PASSWORD, make_client, sample
from fastapi.testclient import TestClient

from app.config import load_settings
from app.db import Database
from app.demo import BudgetedLLM, LLMBudget, RateLimiter, client_ip, reset_loop
from app.llm import HeuristicLLM
from app.main import create_app

DEMO = dict(demo_mode=True, max_input_chars=500, max_upload_bytes=2048)
MAIL = dict(imap_host="imap.test", imap_user="ops@example.com", imap_password=FAKE_PASSWORD)
SECURITY_HEADERS = ("x-content-type-options", "x-frame-options", "referrer-policy", "permissions-policy")


class FakeLLM(HeuristicLLM):
    """Stands in for a paid model: tags its answers and counts how often it is called."""

    name = "anthropic:test"

    def __init__(self):
        self.calls = 0

    def classify_email(self, text):
        self.calls += 1
        return {**super().classify_email(text), "provider": self.name}

    def extract_invoice(self, text):
        self.calls += 1
        return {**super().extract_invoice(text), "provider": self.name}


def paid_app(llm: FakeLLM, **settings):
    app = create_app(settings=replace(BASE_SETTINGS, **settings), llm=llm, backoff=0)
    return TestClient(app)


def email(n: int) -> str:
    return sample("emails", "01_sales_inquiry.txt") + f"\n\nReference {n}"


def post_email(client, n: int):
    r = client.post("/api/runs", json={"workflow": "email_to_crm", "text": email(n)})
    assert r.status_code == 201, r.text
    return r.json()["run"]["id"]


# --------------------------------------------------------------------------- rate limiter
def test_rate_limiter_blocks_then_recovers():
    now = [0.0]
    limiter = RateLimiter([(3, 60)], clock=lambda: now[0])
    assert [limiter.hit("a") for _ in range(3)] == [0, 0, 0]
    wait = limiter.hit("a")
    assert 59 <= wait <= 60                       # must wait for the first request to leave the window
    assert limiter.hit("b") == 0                  # other clients are unaffected
    now[0] = 61
    assert limiter.hit("a") == 0


def test_rate_limiter_enforces_every_window():
    now = [0.0]
    limiter = RateLimiter([(2, 60), (3, 3600)], clock=lambda: now[0])
    assert limiter.hit("a") == 0
    now[0] = 1
    assert limiter.hit("a") == 0
    now[0] = 2
    assert limiter.hit("a") > 0                   # per-minute limit
    now[0] = 61
    assert limiter.hit("a") == 0                  # third request in the hour
    now[0] = 122
    wait = limiter.hit("a")                       # minute window is clear, but the hour is full
    assert wait == pytest.approx(3600 - 122)


def test_client_ip_only_trusts_what_the_proxy_appended():
    assert client_ip("9.9.9.9", "1.2.3.4", hops=0) == "9.9.9.9"            # no proxy: header is ignored
    assert client_ip("10.0.0.1", "forged, 1.2.3.4", hops=1) == "1.2.3.4"   # a forged left entry is ignored
    assert client_ip("10.0.0.1", "forged, 5.6.7.8, 10.0.0.2", hops=2) == "5.6.7.8"
    assert client_ip("10.0.0.1", None, hops=1) == "10.0.0.1"
    assert client_ip(None, None, hops=0) == "unknown"


def test_writes_are_rate_limited_but_reads_are_not():
    with make_client(settings=dict(rate_limit_per_minute=3)) as c:
        assert [c.post("/api/reports/daily/send").status_code for _ in range(3)] == [200, 200, 200]
        blocked = c.post("/api/reports/daily/send")
        assert blocked.status_code == 429
        assert int(blocked.headers["retry-after"]) >= 1
        assert "wait" in blocked.json()["detail"]
        assert all(h in blocked.headers for h in SECURITY_HEADERS)         # 429s carry the headers too
        assert c.get("/api/stats").status_code == 200                       # reading stays open
        assert c.get("/api/health").status_code == 200


def test_each_client_gets_its_own_allowance_behind_a_proxy():
    with make_client(settings=dict(rate_limit_per_minute=1, trusted_proxy_hops=1)) as c:
        a, b = {"x-forwarded-for": "1.1.1.1"}, {"x-forwarded-for": "2.2.2.2"}
        assert c.post("/api/reports/daily/send", headers=a).status_code == 200
        assert c.post("/api/reports/daily/send", headers=a).status_code == 429
        assert c.post("/api/reports/daily/send", headers=b).status_code == 200
        # prepending a made-up address does not buy a fresh allowance
        forged = {"x-forwarded-for": "9.9.9.9, 1.1.1.1"}
        assert c.post("/api/reports/daily/send", headers=forged).status_code == 429


def test_whoami_shows_which_address_the_server_trusts():
    with make_client(settings=dict(trusted_proxy_hops=2)) as c:
        me = c.get("/api/whoami", headers={"x-forwarded-for": "forged, 5.6.7.8, 10.0.0.2"}).json()
        assert me["client_ip"] == "5.6.7.8" and me["trusted_proxy_hops"] == 2
        assert me["x_forwarded_for"] == "forged, 5.6.7.8, 10.0.0.2"
    with make_client() as c:                                                   # no proxy configured: the header is ignored
        me = c.get("/api/whoami", headers={"x-forwarded-for": "1.2.3.4"}).json()
        assert me["client_ip"] == me["peer"] != "1.2.3.4"


def test_whoami_needs_no_api_key():
    with make_client(settings=dict(api_key=FAKE_API_KEY)) as c:
        assert c.get("/api/whoami").status_code == 200
        assert c.get("/api/stats").status_code == 401


def test_no_limits_unless_configured(client):
    assert all(client.post("/api/reports/daily/send").status_code == 200 for _ in range(30))


# --------------------------------------------------------------------------- input caps
def test_demo_rejects_oversized_input():
    with make_client(settings=dict(DEMO, demo_autoseed=False)) as c:
        big = "From: a@b.co\nSubject: x\n\n" + "word " * 200
        r = c.post("/api/runs", json={"workflow": "email_to_crm", "text": big})
        assert r.status_code == 413 and "500 characters" in r.json()["detail"]
        r = c.post("/api/webhooks/email_to_crm", json={"text": big})
        assert r.status_code == 413
        r = c.post("/api/runs/upload", data={"workflow": "email_to_crm"},
                   files={"file": ("big.txt", b"x" * 4096, "text/plain")})
        assert r.status_code == 413 and "too large" in r.json()["detail"]
        r = c.post("/api/runs/upload", data={"workflow": "email_to_crm"},
                   files={"file": ("long.txt", ("From: a@b.co\n\n" + "x" * 600).encode(), "text/plain")})
        assert r.status_code == 413 and "characters" in r.json()["detail"]   # text length is checked after extraction


def test_normal_deployments_keep_the_generous_defaults(client):
    text = "From: Jo <jo@acme.com>\nSubject: Quote please\n\n" + "pricing " * 200
    assert client.post("/api/runs", json={"workflow": "email_to_crm", "text": text}).status_code == 201


# --------------------------------------------------------------------------- health, headers, settings
def test_health_reports_demo_state(client):
    assert client.get("/api/health").json()["demo"] == {
        "enabled": False, "reset_hours": 12, "max_input_chars": None, "ai_calls_left": None}
    with make_client(settings=dict(DEMO, demo_reset_hours=6)) as c:
        demo = c.get("/api/health").json()["demo"]
        assert demo["enabled"] is True and demo["reset_hours"] == 6 and demo["max_input_chars"] == 500


def test_security_headers_on_every_response(client):
    for path in ("/", "/api/health", "/api/stats"):
        r = client.get(path)
        assert all(h in r.headers for h in SECURITY_HEADERS), path
    assert client.get("/").headers["x-frame-options"] == "DENY"


def test_demo_defaults_come_from_one_switch(monkeypatch):
    for name in ("DEMO_MODE", "RATE_LIMIT_PER_MINUTE", "RATE_LIMIT_PER_HOUR", "MAX_INPUT_CHARS",
                 "MAX_UPLOAD_BYTES", "LLM_DAILY_CALL_CAP", "DEMO_RESET_HOURS", "TRUSTED_PROXY_HOPS"):
        monkeypatch.delenv(name, raising=False)
    plain = load_settings()
    assert not plain.demo_mode and plain.rate_limit_per_minute == 0 and plain.llm_daily_call_cap == 0
    assert plain.max_input_chars == 0 and plain.max_upload_bytes == 0

    monkeypatch.setenv("DEMO_MODE", "true")
    demo = load_settings()
    assert demo.demo_mode and demo.rate_limit_per_minute == 15 and demo.rate_limit_per_hour == 120
    assert demo.llm_daily_call_cap == 50 and demo.max_input_chars == 20_000 and demo.max_upload_bytes == 1_048_576

    monkeypatch.setenv("RATE_LIMIT_PER_MINUTE", "5")
    monkeypatch.setenv("LLM_DAILY_CALL_CAP", "0")
    tuned = load_settings()
    assert tuned.rate_limit_per_minute == 5 and tuned.llm_daily_call_cap == 0   # each default can be overridden


# --------------------------------------------------------------------------- seeding and reset
def test_demo_loads_sample_runs_on_startup(client):
    assert client.get("/api/stats").json()["totals"]["runs"] == 0               # normal mode starts empty
    with make_client(settings=dict(DEMO)) as c:
        t = c.get("/api/stats").json()["totals"]
        assert t["runs"] == 10 and t["awaiting_approval"] == 2 and t["blocked"] == 1
    with make_client(settings=dict(DEMO, demo_autoseed=False)) as c:
        assert c.get("/api/stats").json()["totals"]["runs"] == 0


def test_seeding_never_spends_ai_budget():
    llm = FakeLLM()
    with paid_app(llm, demo_mode=True, llm_daily_call_cap=5) as c:
        assert c.get("/api/stats").json()["totals"]["runs"] == 10
        assert c.post("/api/demo/seed").status_code == 200
        assert llm.calls == 0                                                   # samples use the free engine
        post_email(c, 1)
        assert llm.calls == 1


def test_reset_wipes_visitor_data_and_restores_rules():
    with make_client(settings=dict(DEMO)) as c:
        extra = post_email(c, 1)
        edit = c.put("/api/rules/invoice_to_approval", json={"conditions": [{"index": 0, "value": 5000}]})
        assert edit.status_code == 200 and edit.json()["customised"] is True
        assert c.get("/api/stats").json()["totals"]["runs"] == 11

        c.app.state.reset_workspace()

        assert c.get("/api/stats").json()["totals"]["runs"] == 10
        assert c.get(f"/api/runs/{extra}").status_code == 404
        rules = {w["workflow"]: w for w in c.get("/api/rules").json()["workflows"]}
        assert rules["invoice_to_approval"]["customised"] is False
        assert rules["invoice_to_approval"]["conditions"][0]["value"] == 1000
        assert len(c.get("/api/data/contacts").json()) == 5                     # only the sample contacts remain


def test_reset_does_not_refill_the_ai_budget():
    llm = FakeLLM()
    with paid_app(llm, demo_mode=True, llm_daily_call_cap=4) as c:
        post_email(c, 1)
        post_email(c, 2)
        assert c.get("/api/health").json()["demo"]["ai_calls_left"] == 2
        c.app.state.reset_workspace()
        assert c.get("/api/health").json()["demo"]["ai_calls_left"] == 2


def test_reset_loop_keeps_going_after_a_failure():
    calls = []

    def job():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("boom")

    async def go():
        task = asyncio.create_task(reset_loop(0.00001, job))                   # ~36 ms between resets
        await asyncio.sleep(0.4)
        task.cancel()

    asyncio.run(go())
    assert len(calls) >= 2


# --------------------------------------------------------------------------- AI budget
def test_budget_is_spent_then_rules_engine_takes_over():
    llm = FakeLLM()
    with paid_app(llm, llm_daily_call_cap=2) as c:
        ids = [post_email(c, n) for n in (1, 2, 3)]
        providers = []
        for run_id in ids:
            data = c.get(f"/api/runs/{run_id}").json()
            providers.append(data["data"]["classification"])
        assert [p["provider"] for p in providers] == ["anthropic:test", "anthropic:test", "heuristic"]
        assert "budget" in providers[2]["fallback_reason"].lower()
        assert llm.calls == 2                                                   # the third call never reached the model
        logs = " ".join(entry["message"] for entry in c.get(f"/api/runs/{ids[2]}").json()["logs"])
        assert "Daily AI budget reached" in logs                                # and the run log says why
        assert c.get("/api/runs/%d" % ids[2]).json()["status"] != "failed"      # the run itself still works
        assert c.get("/api/health").json()["demo"]["ai_calls_left"] == 0


def test_no_budget_wrapper_for_the_free_engine_or_when_unset():
    with make_client(settings=dict(llm_daily_call_cap=5)) as c:                 # heuristic engine: nothing to cap
        assert c.get("/api/health").json()["demo"]["ai_calls_left"] is None
    llm = FakeLLM()
    with paid_app(llm) as c:                                                    # paid engine but no cap configured
        assert c.get("/api/health").json()["demo"]["ai_calls_left"] is None
        for n in range(5):
            post_email(c, n)
        assert llm.calls == 5


def test_budget_survives_restarts_and_resets_each_day():
    database = Database("sqlite://")
    day = ["2026-01-01"]
    first = LLMBudget(database, cap=2, today=lambda: day[0])
    assert first.try_consume() and first.try_consume() and not first.try_consume()
    restarted = LLMBudget(database, cap=2, today=lambda: day[0])               # same database, new process
    assert restarted.left() == 0 and not restarted.try_consume()
    day[0] = "2026-01-02"
    assert restarted.left() == 2 and restarted.try_consume()


def test_budgeted_llm_passes_results_through_while_budget_lasts():
    inner = FakeLLM()
    llm = BudgetedLLM(inner, LLMBudget(Database("sqlite://"), cap=1))
    assert llm.name == "anthropic:test"
    first = llm.extract_invoice(sample("invoices", "01_office_supplies.txt"))
    assert first["provider"] == "anthropic:test" and "fallback_reason" not in first
    second = llm.extract_invoice(sample("invoices", "01_office_supplies.txt"))
    assert second["provider"] == "heuristic" and second["vendor"] == first["vendor"]
    assert inner.calls == 1


# --------------------------------------------------------------------------- mailbox
def test_public_demo_never_reads_a_mailbox():
    with make_client(settings=dict(DEMO, **MAIL)) as c:
        status = c.get("/api/mailbox").json()
        assert status["configured"] is False and status["host"] is None and status["user"] is None
        assert c.post("/api/mailbox/poll").status_code == 409
    with make_client(settings=dict(MAIL)) as c:                                 # outside demo mode it is still configured
        assert c.get("/api/mailbox").json()["configured"] is True
