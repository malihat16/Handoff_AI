# Handoff AI

A configurable AI workflow-automation platform. It ingests e-mails and invoices (text or PDF), uses an LLM to classify and extract structured data, applies business rules, asks a human for approval when needed, updates downstream systems, and reports on results.

Two workflows ship out of the box, defined in [`workflows.json`](workflows.json):

| Workflow | Steps |
|---|---|
| `email_to_crm` | classify e-mail → upsert CRM contact → hold complaints for review → create prioritised task → notify |
| `invoice_to_approval` | extract fields → validate → block duplicates → save → approval if total > 1,000 or low confidence → notify |

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
uvicorn app.asgi:app --reload   # http://localhost:8000
pytest                          # 175 tests
```

Click **Load demo data** in the dashboard to run sample e-mails and invoices. Upload `samples/pdf/palm_logistics_invoice.pdf` to try PDF extraction.

- **Docker (Postgres + app):** `echo "POSTGRES_PASSWORD=$(openssl rand -hex 16)" >> .env && docker compose up --build` (the database password is yours; none is shipped)
- **Real LLM:** `export ANTHROPIC_API_KEY=...` (optional `LLM_MODEL`). Without a key, a deterministic heuristic engine is used, so it runs offline and tests are reproducible.

## Architecture

```
 e-mail / PDF / webhook ──► FastAPI ──► Engine (app/engine.py) ──► SQLAlchemy (SQLite / Postgres)
                                          • runs steps from workflows.json
 React dashboard ◄────────────────        • retries, pause/resume, per-step logs
                                          └► Steps (app/steps.py) ► LLM layer (Claude ⇄ heuristic fallback)
```

## Key design decisions

- **Workflows are data, not code.** Ordered steps plus parameters in JSON; unknown steps are rejected at startup.
- **Reliable by default.** Permanent errors fail fast, transient ones retry with exponential backoff. Failed steps roll back, runs can resume from the failed step, and steps are idempotent.
- **Duplicate prevention.** Identical inputs return the existing run; the same invoice number from the same vendor is caught by the validator.
- **Human in the loop.** Declarative approval conditions (`gt`, `lt`, `in`, `eq`, `nonempty`); pending invoices are saved first so duplicates are blocked while waiting.
- **Guarding against LLM mistakes.** Sender e-mails are parsed deterministically. Every invoice value an engine returns (vendor, number, dates, amounts) is checked against the source text, and one that cannot be found sends the invoice to a person whatever the total or confidence. That is a declarative approval rule, so it shows in Settings and the approver's reason names the values; the Claude path also caps confidence at 0.3 when the number or total is not grounded. Documents are treated as untrusted input, and API errors fall back to the heuristic engine.
- **Measured, not assumed.** A hand-labelled set and a harness score every engine and replay its answers through the real approval rules to count "silent errors" (see Measuring the AI). Per-value evidence shows reviewers where each value came from.
- **Security basics.** Optional `API_KEY`, upload limits, non-root container, React-escaped output.

## API

Docs at `/docs`.

```bash
# submit text
curl -X POST localhost:8000/api/runs -H 'content-type: application/json' \
  -d '{"workflow":"email_to_crm","text":"From: Jo <jo@acme.com>\nSubject: Quote please\n\nPricing for 20 users?"}'

# submit a PDF
curl -X POST localhost:8000/api/runs/upload -F workflow=invoice_to_approval -F file=@samples/pdf/palm_logistics_invoice.pdf

# approve / reject / retry
curl -X POST localhost:8000/api/runs/7/approve -H 'content-type: application/json' -d '{"approver":"hammad"}'
curl -X POST localhost:8000/api/runs/7/reject
curl -X POST localhost:8000/api/runs/9/retry
```

Also: `GET /api/runs`, `/api/stats`, `/api/reports/daily`, `/api/data/{contacts|tasks|invoices|notifications}`, `/api/workflows`, `/api/health`, and `POST /api/webhooks/{workflow}` for n8n/Zapier. Set `DAILY_REPORT_HOUR_UTC` to queue a daily report.

## Mailbox intake (IMAP / Gmail)

Set `IMAP_HOST`, `IMAP_USER` and `IMAP_PASSWORD` (for Gmail, an
[app password](https://myaccount.google.com/apppasswords), not your normal one) and Handoff checks the inbox every
`IMAP_POLL_SECONDS` seconds. Mail with a PDF attached runs as an invoice, everything else runs as Email to CRM.
Safety rules: only unread mail from the last `IMAP_LOOKBACK_DAYS` days is read, at most `IMAP_MAX_PER_POLL` messages per
check, mail is fetched with `BODY.PEEK` and marked read only after Handoff has dealt with it, and a message it cannot use
(for example a corrupt PDF) is reported in Settings instead of being retried forever. `POST /api/mailbox/poll` (or **Check now** in Settings)
runs a check on demand, and `GET /api/mailbox` shows the status.

## Approval rules editor

Settings, then Approval rules, edits the thresholds in `workflows.json` (invoice total, AI confidence, which email topics need a person)
and the time-saved estimate. Edits are validated, stored in the database as overrides (the file is never modified), apply to new
runs immediately, and **Reset to defaults** removes them. API: `GET /api/rules`, `PUT` and `DELETE /api/rules/{workflow}`.

## OCR for scanned PDFs

A PDF with no text layer is rendered with `pypdfium2` and read with Tesseract (`pytesseract`). The Docker image installs `tesseract-ocr`;
locally install it with `brew install tesseract` or `sudo apt install tesseract-ocr`. `python scripts/make_scanned_pdf.py` regenerates the
scan-style sample in `samples/pdf/`.

## Evidence: where each value came from

On every run, each extracted value is shown with where it came from in the original text. Pick a value and its source lights up in
the document, scrolled into view. Each value gets one of five labels, always an icon and a word, never colour alone:

| Label | Meaning |
|---|---|
| In the document | the value appears in the text, and the spans say where |
| Backed by wording | a judgement (intent, priority) supported by words that appear in the email |
| AI judgement | a judgement with no telltale wording, or a value worked out rather than written |
| **Not in the document** | the AI returned it but it cannot be found: a possible invention |
| Not found | the AI returned nothing for this field |

It also checks that an invoice's subtotal and tax add up to its total. A value that is **not in the document** also sends the invoice to a person, whatever the
confidence or the total, for every engine (a rule in Settings, under Approval rules). The check is deterministic (`app/evidence.py`) and looks only at the text and
the extracted data, so it applies equally to the rules engine and to Claude. It understands both `1,234.50` and `1.234,50`, many date
formats including "5th October 2026", accented names, and it refuses to find a name inside an email address.

## Measuring the AI

The **AI evaluation** page answers two questions with data: how often is the AI right, and when it is wrong, does anyone find out?
It scores an engine on 46 hand-labelled documents (see [`eval/README.md`](eval/README.md)) and replays every answer through the app's real
validation and approval rules, so each mistake is classed as *stopped by a check*, *sent to a person*, or *went straight through*, which is
a **silent error**. It also shows accuracy per field, an intent confusion matrix, whether the confidence score separates right from wrong,
and accuracy for each kind of trouble the documents were written to cause.

```bash
python -m app.evals                                              # the rules engine, no key needed
ANTHROPIC_API_KEY=your-key python -m app.evals --engine anthropic --save    # Claude; the page then shows both side by side
```

Scoring Claude is a command, not a button, so that visitors to a public demo can never spend API credit. The set is deliberately hard,
so read the numbers as a comparison and a map of weak spots.

Measured on the built-in rules engine (Claude has not been scored in this repository yet; do that with your own key):

- It gets all 18 straightforward documents right and 5 of the 28 hard ones.
- **12 of its 23 wrong answers were silent errors.** Intent is right on 14 of 27 emails, and 12 wrong emails were processed with nobody looking.
  Support requests with no keyword from its list were filed as "General": it found 3 of 8.
- A European-format invoice for 10,174.50 was read as 50.00, and because 0 + 50 = 50 it passed the arithmetic check. The first run of this evaluation found it going straight
  through; it is now sent to a person, because 50.00 is not in the document.
- Its confidence barely separates right from wrong on invoices (0.98 when right, 0.84 when wrong).
- Only 3 of 40 wrong values were not in the document at all, so that check can stop only a minority of mistakes. On this set it stopped one answer and sent no correct
  one to a person by mistake (a perfect engine would trip it on 1 of 46 documents, an OCR-damaged date). The remaining 12 silent errors are email intents, which are
  judgements with nothing to look up in the document; a better engine or a stricter rule for "General" is the way to catch those.

## Hosting a public demo

Setting `DEMO_MODE=true` makes it safe to put Handoff on a public URL, where strangers can press every button
and the AI key behind it costs real money. One switch turns on:

| Protection | Default in demo mode | Override |
|---|---|---|
| **Daily AI budget.** Paid Claude calls per UTC day, counted in the database so a restart does not refill it. When it is spent, runs keep working on the built-in rules engine and the run log says why. | 50 | `LLM_DAILY_CALL_CAP` (0 = unlimited) |
| **Rate limits** on every write request, per visitor. Reads stay open. | 15 per minute, 120 per hour | `RATE_LIMIT_PER_MINUTE`, `RATE_LIMIT_PER_HOUR` |
| **Input caps.** Pasted text and uploaded files. | 20,000 characters, 1 MB | `MAX_INPUT_CHARS`, `MAX_UPLOAD_BYTES` |
| **Scheduled wipe.** The shared workspace is deleted and the sample runs are loaded again, so uploads never live long. The AI budget is *not* reset. | every 12 hours | `DEMO_RESET_HOURS` (0 = never) |
| **Sample data on startup.** The first visitor lands on a populated dashboard. It is always processed by the free rules engine, so a cold start never spends AI budget. | on | `DEMO_AUTOSEED` |
| **No mailbox.** IMAP is switched off, because visitors could read the mail. | always | |
| Security headers (`nosniff`, `X-Frame-Options: DENY`, referrer and permissions policies) | always on, demo or not | |

The dashboard shows a dismissible notice and warns in the upload dialog not to submit real documents.
On Render, `render.yaml` sets all of this up: push the repo, choose **New, Blueprint**, and optionally paste an
`ANTHROPIC_API_KEY`. It uses a throwaway SQLite file, so there is no database to expire.

**Set a spend limit in the Anthropic console too.** The daily budget bounds the number of calls, and each call
reads at most 20,000 characters, but a limit on the account is the real backstop.

**Check the proxy setting after deploying.** Behind a host's proxies, the visitor's address is read from
`X-Forwarded-For`, counting `TRUSTED_PROXY_HOPS` entries from the right (anything further left is supplied by the
client and can be forged, so it is ignored). Render puts Cloudflare and its own load balancer in front of the app,
so `render.yaml` sets 2, but verify it on your own deployment:

```bash
curl https://YOUR-APP.onrender.com/api/whoami
curl -H 'X-Forwarded-For: 1.2.3.4' https://YOUR-APP.onrender.com/api/whoami
```

`client_ip` must be your own public address in **both** responses. If it shows a Cloudflare or Render address,
lower the number; if the second response shows `1.2.3.4`, raise it.

## Adding a workflow

1. Write a step in `app/steps.py` (`fn(ctx, params)`, raise `PermanentError` for non-retryable problems) and register it in `STEPS`.
2. Add a workflow to `workflows.json`. It shows up in the dashboard and API immediately.

## Frontend

React 18 + TypeScript (Vite) in `frontend/`. The built output is committed in `app/static`, so running the Python app needs no Node. To work on the UI: `cd frontend && npm install && npm run dev`, then `npm run build`. `npm test` runs the frontend unit tests.

## Limitations / next steps

- **Notifications are an outbox table.** Slack/e-mail delivery is stubbed; wiring real delivery is one step function.
- **The "CRM" is a local table.** Swap `upsert_contact` for a HubSpot/Salesforce REST call to integrate a real one.
- **Runs execute inside the request.** Fine for a demo; production would push runs onto a queue (Celery/RQ) with workers.
- **"Hours saved" is an estimate** from `minutes_saved` in `workflows.json`; it's configuration, not measurement.
- **OCR is English-only and works best on clear scans.** Add language packs (`tesseract-ocr-ara` for Arabic invoices) and a language setting to extend it.
- **The evaluation set is small and written by one person.** 46 documents move a percentage by two points a case, and the labels reflect one
  judgement. It is a map of weak spots and a way to compare engines, not a forecast for real mail. Growing it with real (anonymised) documents is the next step.
- **Checking against the document only catches invented values.** An invoice with a value that is not in its text goes to a person, for every engine. A wrong
  *judgement* (an angry email filed as "General") has no value to look up, so it still depends on the confidence score, which barely separates right from wrong here.
- **That check can be wrong in the cautious direction.** A correct value repaired from badly scanned text cannot be found literally, so it is sent for review. The cost is one
  extra look; the rule can be switched off in Settings.
- **The public demo shares one workspace.** Every visitor sees everyone else's runs until the next wipe, which is why it warns
  against uploading real documents. Per-visitor workspaces would be the proper fix.
- **Mailbox intake is polling, not push.** It is simple and works everywhere; Gmail API push or a webhook would react faster. It has been tested against a fake IMAP server, so try it with your own account before demoing it.
- The Claude-backed path is covered by tests using a stubbed client; test it with your own key before demoing it live.
