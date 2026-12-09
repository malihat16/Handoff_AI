import asyncio
import contextlib
import copy
import hmac
import logging
import math
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI, File, Form, Header, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from .config import BASE_DIR, Settings, load_settings, load_workflows
from .db import Contact, Database, Invoice, Notification, RuleOverride, Run, Task
from .demo import BudgetedLLM, LLMBudget, RateLimiter, client_ip, reset_demo, reset_loop
from .engine import Engine, EngineError
from .ingest import MAX_BYTES, extract_text
from . import evals as evals_mod
from . import rules as rules_mod
from .llm import HeuristicLLM, build_llm
from .mailbox import Mailbox, MailSettings
from .reports import compute_stats, daily_report, send_daily_report
from .serializers import row_to_dict, run_to_dict
from .steps import STEPS

STATIC_DIR = Path(__file__).parent / "static"
SAMPLES_DIR = BASE_DIR / "samples"
DATA_MODELS = {"contacts": Contact, "tasks": Task, "invoices": Invoice, "notifications": Notification}
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",                       # nobody should be able to frame the approve button
    "Referrer-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}


class RunIn(BaseModel):
    workflow: str
    text: str = Field(min_length=1, max_length=200_000)
    source: str = "api"


class WebhookIn(BaseModel):
    text: str = Field(min_length=1, max_length=200_000)
    source: str = "webhook"


class RuleEdit(BaseModel):
    index: int
    enabled: bool | None = None
    value: float | list[str] | None = None


class RulesIn(BaseModel):
    minutes_saved: int | None = None
    reason: str | None = Field(default=None, max_length=200)
    conditions: list[RuleEdit] = []
    updated_by: str | None = Field(default=None, max_length=120)


class DecisionIn(BaseModel):
    approver: str = Field(default="reviewer", max_length=120)
    comment: str | None = Field(default=None, max_length=1000)


async def _report_loop(database: Database, workflows: dict, hour: int) -> None:
    def job() -> None:
        with database.sessionmaker() as db:
            send_daily_report(db, workflows)

    while True:
        now = datetime.now(timezone.utc)
        nxt = now.replace(hour=hour, minute=0, second=0, microsecond=0)
        if nxt <= now:
            nxt += timedelta(days=1)
        await asyncio.sleep((nxt - now).total_seconds())
        await asyncio.to_thread(job)


def create_app(settings: Settings | None = None, llm=None, database_url: str | None = None,
               steps: dict | None = None, workflows: dict | None = None,
               backoff: float | None = None, imap_factory=None) -> FastAPI:
    settings = settings or load_settings()
    database = Database(database_url or settings.database_url)
    llm = llm or build_llm(settings.anthropic_api_key, settings.llm_model)
    budget = None
    if settings.llm_daily_call_cap > 0 and llm.name != "heuristic":     # only paid models need a cap
        budget = LLMBudget(database, settings.llm_daily_call_cap)
        llm = BudgetedLLM(llm, budget)
    wf_config = workflows if workflows is not None else load_workflows(settings.workflows_path)
    default_config = copy.deepcopy(wf_config)       # what workflows.json says, kept for "reset"
    with database.sessionmaker() as _db:
        rules_mod.load_overrides(_db, wf_config)
    retry_backoff = settings.retry_backoff if backoff is None else backoff
    engine = Engine(wf_config, steps or STEPS, llm, max_retries=settings.max_retries, backoff=retry_backoff)
    # Sample data in a public demo is always processed by the free rules engine, so a cold start or a
    # scheduled reset never spends AI budget.
    seed_engine = (Engine(wf_config, steps or STEPS, HeuristicLLM(), max_retries=settings.max_retries,
                          backoff=retry_backoff) if settings.demo_mode else engine)

    # A public demo never reads a real inbox: strangers would be able to see the mail.
    mail_settings = (MailSettings() if settings.demo_mode else
                     MailSettings(host=settings.imap_host, port=settings.imap_port, user=settings.imap_user,
                                  password=settings.imap_password, folder=settings.imap_folder,
                                  poll_seconds=settings.imap_poll_seconds, lookback_days=settings.imap_lookback_days,
                                  max_per_poll=settings.imap_max_per_poll, use_ssl=settings.imap_ssl))
    mailbox = Mailbox(mail_settings, database, engine, imap_factory=imap_factory)

    def run_seed(db: Session, eng: Engine) -> list[dict]:
        """Run every bundled sample through its workflow (idempotent thanks to dedup)."""
        plan = [("email_to_crm", SAMPLES_DIR / "emails"), ("invoice_to_approval", SAMPLES_DIR / "invoices")]
        results = []
        for workflow, folder in plan:
            for path in sorted(folder.glob("*.txt")):
                run, duplicate = eng.submit(db, workflow, path.read_text(encoding="utf-8"), f"demo:{path.name}")
                results.append({"file": path.name, "run_id": run.id, "status": run.status, "duplicate": duplicate})
        return results

    def seed_if_empty() -> None:
        with database.sessionmaker() as db:
            if not db.scalar(select(func.count()).select_from(Run)):
                run_seed(db, seed_engine)

    def reset_workspace() -> None:
        reset_demo(database, wf_config, default_config, lambda db: run_seed(db, seed_engine))

    limiter = None
    if settings.rate_limit_per_minute > 0 or settings.rate_limit_per_hour > 0:
        limiter = RateLimiter([(n, w) for n, w in ((settings.rate_limit_per_minute, 60),
                                                   (settings.rate_limit_per_hour, 3600)) if n > 0])

    def check_size(text: str) -> None:
        if settings.max_input_chars and len(text) > settings.max_input_chars:
            raise EngineError(f"This demo accepts up to {settings.max_input_chars:,} characters per run "
                              f"(this one has {len(text):,}).", 413)

    async def _mail_loop() -> None:
        while True:
            try:
                await asyncio.to_thread(mailbox.poll_once)
            except EngineError:
                pass                                   # already recorded in mailbox.last_error
            except Exception:  # noqa: BLE001 - keep the loop alive whatever happens
                logging.getLogger("handoff.mailbox").exception("Unexpected mailbox error")
            await asyncio.sleep(settings.imap_poll_seconds)

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        task = demo_task = None
        mail_task = asyncio.create_task(_mail_loop()) if mailbox.settings.configured else None
        if settings.daily_report_hour_utc is not None:
            task = asyncio.create_task(_report_loop(database, wf_config, settings.daily_report_hour_utc))
        if settings.demo_mode:
            if settings.demo_autoseed:
                await asyncio.to_thread(seed_if_empty)      # first visitor lands on a populated dashboard
            if settings.demo_reset_hours > 0:
                demo_task = asyncio.create_task(reset_loop(settings.demo_reset_hours, reset_workspace))
        yield
        for t in (mail_task, task, demo_task):
            if t:
                t.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await t

    app = FastAPI(title="Handoff AI", version="1.0.0", lifespan=lifespan)
    app.state.engine = engine
    app.state.database = database
    app.state.reset_workspace = reset_workspace

    @app.exception_handler(EngineError)
    async def engine_error_handler(_, exc: EngineError):
        return JSONResponse(status_code=exc.status_code, content={"detail": str(exc)})

    def caller_ip(request: Request) -> str:
        return client_ip(request.client.host if request.client else None,
                         request.headers.get("x-forwarded-for"), settings.trusted_proxy_hops)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        """Rate-limit write requests (when configured) and add security headers to every response."""
        wait = 0.0
        if limiter and request.method in WRITE_METHODS and request.url.path.startswith("/api/"):
            wait = limiter.hit(caller_ip(request))
        if wait > 0:
            seconds = max(1, math.ceil(wait))
            response = JSONResponse(
                status_code=429, headers={"Retry-After": str(seconds)},
                content={"detail": f"You're going a little fast. Please wait {seconds} "
                                   f"second{'s' if seconds != 1 else ''} and try again."})
        else:
            response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        return response

    def get_db():
        session = database.sessionmaker()
        try:
            yield session
        finally:
            session.close()

    def require_key(x_api_key: str | None = Header(default=None)) -> None:
        if settings.api_key and not hmac.compare_digest(
                (x_api_key or "").encode(), settings.api_key.encode()):
            raise HTTPException(status_code=401, detail="Invalid or missing X-API-Key")

    def get_run(db: Session, run_id: int) -> Run:
        run = db.get(Run, run_id)
        if run is None:
            raise HTTPException(status_code=404, detail=f"Run #{run_id} not found")
        return run

    def ser(run: Run, detail: bool = False) -> dict:
        step_names = [s["step"] for s in wf_config.get(run.workflow, {}).get("steps", [])]
        return run_to_dict(run, detail=detail, steps=step_names)

    @app.get("/api/health")
    def health():
        return {"status": "ok", "llm": llm.name, "auth_required": bool(settings.api_key),
                "workflows": list(wf_config),
                "demo": {"enabled": settings.demo_mode, "reset_hours": settings.demo_reset_hours,
                         "max_input_chars": settings.max_input_chars or None,
                         "ai_calls_left": budget.left() if budget else None}}

    @app.get("/api/whoami")
    def whoami(request: Request):
        """The address the server believes the caller has. After deploying behind a proxy, call this to check
        TRUSTED_PROXY_HOPS: client_ip must be your own public address, even when you send a forged
        X-Forwarded-For header."""
        return {"client_ip": caller_ip(request), "peer": request.client.host if request.client else None,
                "x_forwarded_for": request.headers.get("x-forwarded-for"),
                "trusted_proxy_hops": settings.trusted_proxy_hops}

    api = APIRouter(prefix="/api", dependencies=[Depends(require_key)])

    @api.get("/workflows")
    def list_workflows():
        return [
            {"name": name, "description": wf.get("description", ""), "trigger": wf.get("trigger"),
             "minutes_saved": wf.get("minutes_saved", 0), "steps": [s["step"] for s in wf["steps"]]}
            for name, wf in wf_config.items()
        ]

    eval_cache: dict = {}

    @api.get("/eval")
    def evaluation():
        """How accurate each engine is on the labelled documents (see app/evals.py). Read-only: scoring Claude
        spends API credit, so that is done from the command line and the saved result is shown here."""
        try:
            out = evals_mod.report(default_config, cache=eval_cache)
        except (OSError, ValueError) as exc:        # the labelled documents are missing or unreadable in this build
            raise HTTPException(status_code=503, detail="The evaluation documents are not available in this build.") from exc
        out["claude_configured"] = bool(settings.anthropic_api_key)
        return out

    @api.get("/mailbox")
    def mailbox_status():
        return mailbox.status()

    @api.post("/mailbox/poll")
    def mailbox_poll():
        return {"result": mailbox.poll_once(), "status": mailbox.status()}

    @api.get("/rules")
    def get_rules(db: Session = Depends(get_db)):
        overrides = {o.workflow: o for o in db.query(RuleOverride).all()}
        return {"workflows": [rules_mod.describe(n, wf, default_config[n], overrides.get(n))
                              for n, wf in wf_config.items()],
                "intents": list(rules_mod.INTENTS)}

    def _rule_view(db: Session, name: str) -> dict:
        return rules_mod.describe(name, wf_config[name], default_config[name], db.get(RuleOverride, name))

    @api.put("/rules/{workflow}")
    def put_rules(workflow: str, body: RulesIn, db: Session = Depends(get_db)):
        if workflow not in wf_config:
            raise HTTPException(status_code=404, detail=f"Unknown workflow '{workflow}'")
        payload = body.model_dump(exclude_none=True, exclude={"updated_by"})
        payload["conditions"] = [c.model_dump(exclude_none=True) for c in body.conditions]
        data = rules_mod.build_override(wf_config[workflow], payload)
        rules_mod.apply_override(wf_config[workflow], data)
        rules_mod.save_override(db, workflow, data, body.updated_by)
        return _rule_view(db, workflow)

    @api.delete("/rules/{workflow}")
    def reset_rules(workflow: str, db: Session = Depends(get_db)):
        if workflow not in wf_config:
            raise HTTPException(status_code=404, detail=f"Unknown workflow '{workflow}'")
        row = db.get(RuleOverride, workflow)
        if row is not None:
            db.delete(row)
            db.commit()
        rules_mod.restore_defaults(wf_config[workflow], default_config[workflow])
        return _rule_view(db, workflow)

    @api.post("/runs", status_code=201)
    def create_run(body: RunIn, response: Response, db: Session = Depends(get_db)):
        check_size(body.text)
        run, duplicate = engine.submit(db, body.workflow, body.text, body.source)
        if duplicate:
            response.status_code = 200
        return {"duplicate": duplicate, "run": ser(run)}

    @api.post("/webhooks/{workflow}", status_code=201)
    def webhook(workflow: str, body: WebhookIn, response: Response, db: Session = Depends(get_db)):
        """Entry point for n8n / Zapier / any HTTP caller."""
        check_size(body.text)
        run, duplicate = engine.submit(db, workflow, body.text, body.source)
        if duplicate:
            response.status_code = 200
        return {"duplicate": duplicate, "run": ser(run)}

    @api.post("/runs/upload", status_code=201)
    def upload_run(response: Response, workflow: str = Form(...), file: UploadFile = File(...),
                   db: Session = Depends(get_db)):
        limit = settings.max_upload_bytes or MAX_BYTES
        text = extract_text(file.filename or "", file.file.read(limit + 1), max_bytes=limit)
        check_size(text)
        run, duplicate = engine.submit(db, workflow, text, f"upload:{file.filename}")
        if duplicate:
            response.status_code = 200
        return {"duplicate": duplicate, "run": ser(run)}

    @api.get("/runs")
    def list_runs(status: str | None = None, workflow: str | None = None,
                  q: str | None = Query(None, max_length=100),
                  limit: int = Query(50, ge=1, le=200), db: Session = Depends(get_db)):
        stmt = select(Run).order_by(Run.id.desc()).limit(limit)
        if status:
            stmt = stmt.where(Run.status == status)
        if workflow:
            stmt = stmt.where(Run.workflow == workflow)
        if q and q.strip():
            term = q.strip()
            like = "%" + term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            cond = Run.input_text.ilike(like, escape="\\")
            if term.lstrip("#").isdigit():
                cond = or_(cond, Run.id == int(term.lstrip("#")))
            stmt = stmt.where(cond)
        return [ser(r) for r in db.scalars(stmt)]

    @api.get("/runs/{run_id}")
    def run_detail(run_id: int, db: Session = Depends(get_db)):
        return ser(get_run(db, run_id), detail=True)

    @api.post("/runs/{run_id}/approve")
    def approve(run_id: int, body: DecisionIn | None = None, db: Session = Depends(get_db)):
        body = body or DecisionIn()
        return ser(engine.decide(db, get_run(db, run_id), True, body.approver, body.comment),
                           detail=True)

    @api.post("/runs/{run_id}/reject")
    def reject(run_id: int, body: DecisionIn | None = None, db: Session = Depends(get_db)):
        body = body or DecisionIn()
        return ser(engine.decide(db, get_run(db, run_id), False, body.approver, body.comment),
                           detail=True)

    @api.post("/runs/{run_id}/retry")
    def retry(run_id: int, db: Session = Depends(get_db)):
        return ser(engine.retry(db, get_run(db, run_id)), detail=True)

    @api.get("/stats")
    def stats(db: Session = Depends(get_db)):
        return compute_stats(db, wf_config)

    @api.get("/reports/daily")
    def report(day: date | None = Query(None, alias="date"), db: Session = Depends(get_db)):
        return daily_report(db, wf_config, day)

    @api.post("/reports/daily/send")
    def report_send(db: Session = Depends(get_db)):
        return send_daily_report(db, wf_config)

    @api.get("/data/{kind}")
    def data(kind: str, limit: int = Query(100, ge=1, le=500), db: Session = Depends(get_db)):
        model = DATA_MODELS.get(kind)
        if model is None:
            raise HTTPException(status_code=404, detail=f"Unknown collection '{kind}'")
        return [row_to_dict(r) for r in db.scalars(select(model).order_by(model.id.desc()).limit(limit))]

    @api.post("/demo/seed")
    def seed(db: Session = Depends(get_db)):
        """Run every bundled sample through its workflow (idempotent thanks to dedup)."""
        results = run_seed(db, seed_engine)
        return {"submitted": len(results), "new": sum(not r["duplicate"] for r in results),
                "duplicates": sum(r["duplicate"] for r in results), "runs": results}

    app.include_router(api)

    # The React dashboard is built into app/static (see frontend/); hashed assets are immutable.
    app.mount("/assets", StaticFiles(directory=STATIC_DIR / "assets", check_dir=False), name="assets")

    @app.get("/", include_in_schema=False)
    def dashboard():
        return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/favicon.svg", include_in_schema=False)
    def favicon():
        return FileResponse(STATIC_DIR / "favicon.svg", media_type="image/svg+xml")

    return app
