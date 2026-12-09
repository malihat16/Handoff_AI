# Handoff AI

A configurable AI workflow-automation platform. It ingests e-mails and invoices (text or PDF), uses an LLM to
classify and extract structured data, applies business rules, asks a human for approval when needed, updates
downstream systems (CRM, invoice ledger, task list, notifications) and reports on the results.

Two complete workflows ship out of the box, defined in [`workflows.json`](workflows.json):

| Workflow | What it does |
|---|---|
| `email_to_crm` | classify e-mail → upsert CRM contact → **hold complaints for human review** → create prioritised task → notify |
| `invoice_to_approval` | extract fields → validate (required fields, arithmetic, currency) → block duplicates → save → **approval if total > 1,000 or low confidence** → mark approved → notify |

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
uvicorn app.asgi:app --reload        # open http://localhost:8000
pytest                               # 175 tests
```

Click **Load demo data** in the dashboard: it runs 5 sample e-mails and 5 sample invoices, leaving approvals
waiting, a duplicate invoice caught and a bad invoice failed, so every feature has something to show.
Upload `samples/pdf/palm_logistics_invoice.pdf` to see PDF extraction.

**With Docker (Postgres + app):** `docker compose up --build` → http://localhost:8000

**With a real LLM:** `export ANTHROPIC_API_KEY=...` (optional `LLM_MODEL`). Without a key, a deterministic
heuristic engine is used, so the project always runs offline and tests are reproducible.

## Architecture

```
  e-mail text / PDF / webhook (n8n)          ┌────────────────────────────────────┐
  ───────────────────────────────►  FastAPI  │  Engine (app/engine.py)            │
                                      API    │   • dedup by content hash          │
                                             │   • runs steps from workflows.json │
 Dashboard (React SPA, app/static) ◄─────┘       │   • retry + exponential backoff    │
                                             │   • pause/resume for approvals     │
        Step library (app/steps.py)  ◄───────┤   • per-step logs, durations       │
        classify · extract · validate        └──────────────┬─────────────────────┘
        approve · upsert · task · notify                    │
                       │                                    ▼
              LLM layer (app/llm.py)               SQLAlchemy → SQLite / PostgreSQL
              Claude API  ⇄  heuristic fallback    runs · logs · contacts · tasks · invoices · notifications
```

### Design decisions worth talking about

- **Workflows are data, not code.** A workflow is an ordered list of registered steps plus parameters
  (approval thresholds, templates). Changing the invoice threshold or adding a notification is a JSON edit.
  Unknown steps are rejected at startup.
- **Reliability.** Steps raising `PermanentError` (bad input, duplicates) fail fast; anything else is treated as
  transient and retried with exponential backoff. A failed step is rolled back, so no partial writes. Run state is
  snapshotted after every step, so a failed run can be **resumed from the failed step** and an approval pause
  survives restarts. Steps are idempotent, so retries never create duplicate tasks or invoices.
- **Duplicate prevention at two levels.** Identical inputs (whitespace-insensitive) return the existing run;
  the same invoice number from the same vendor in a *different* layout is caught by the validator.
- **Human in the loop.** Approval conditions are declarative (`gt`, `lt`, `in`, `eq`). Pending invoices are saved
  *before* approval so duplicates are blocked even while waiting; rejecting frees the invoice number again.
- **Defence against LLM mistakes.** The model never supplies identifiers it could invent: sender e-mail is parsed
  deterministically. Every invoice value any engine returns (vendor, number, dates, amounts) is checked against the
  source document, and one that cannot be found sends the invoice to a human even if it is small and the model was
  confident; that is a declarative approval rule, so it appears in Settings and names the values in the approver's
  reason. The Claude path also caps its confidence at 0.3 when the number or total is not grounded. Prompts treat documents as untrusted data (prompt-injection aware), and any API/parse error
  falls back to the heuristic engine and is recorded in the run log.
- **Measured, not assumed.** A labelled set and a harness score every engine and replay its answers through the real approval
  rules, which is how the "silent errors" above were found (see Measuring the AI). Per-value evidence shows reviewers where each value came from.
- **Security basics.** Optional `API_KEY` (constant-time compare), upload size/type limits, non-root container,
  dashboard is React, which escapes all e-mail content by default (no raw HTML injection anywhere).

## API (OpenAPI docs at `/docs`)

```bash
# submit text
curl -X POST localhost:8000/api/runs -H 'content-type: application/json' \
  -d '{"workflow":"email_to_crm","text":"From: Jo <jo@acme.com>\nSubject: Quote please\n\nHi, pricing for 20 users?"}'

# submit a PDF
curl -X POST localhost:8000/api/runs/upload -F workflow=invoice_to_approval -F file=@samples/pdf/palm_logistics_invoice.pdf

# approve / reject / retry
curl -X POST localhost:8000/api/runs/7/approve -H 'content-type: application/json' -d '{"approver":"hammad"}'
curl -X POST localhost:8000/api/runs/7/reject
curl -X POST localhost:8000/api/runs/9/retry

# n8n / Zapier: an "HTTP Request" node can POST here
curl -X POST localhost:8000/api/webhooks/email_to_crm -H 'content-type: application/json' -d '{"text":"...","source":"n8n"}'
```

Other endpoints: `GET /api/runs`, `/api/runs/{id}`, `/api/stats`, `/api/reports/daily`,
`POST /api/reports/daily/send`, `/api/data/{contacts|tasks|invoices|notifications}`, `/api/workflows`, `/api/health`.
Set `DAILY_REPORT_HOUR_UTC=5` to queue the daily report automatically every day.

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

## Adding your own workflow

1. Write a step in `app/steps.py` (`fn(ctx, params)`, raise `PermanentError` for non-retryable problems) and
   register it in `STEPS`.
2. Add a workflow to `workflows.json` using your steps.
3. It appears in the dashboard and API immediately.

## Honest limitations (and what I'd do next)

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
- **Dashboard is React 18 + TypeScript (Vite)**, source in `frontend/`. The built output is committed in `app/static`, so running the Python app needs no Node. To work on the UI: `cd frontend && npm install && npm run dev` (proxies `/api` to localhost:8000), then `npm run build` to refresh `app/static`. `npm test` runs the frontend unit tests.
- The Claude-backed path is covered by tests using a stubbed client; test it with your own key before demoing it live.

## CV bullets (edit to taste)

- Built **Handoff AI**, a configurable workflow-automation platform (Python, FastAPI, SQLAlchemy, PostgreSQL, Docker)
  that turns e-mails and PDF invoices into CRM updates, tasks and approved invoices using LLM classification and extraction.
- Designed a JSON-configured, resumable workflow engine with exponential-backoff retries, transient/permanent error
  handling, idempotent steps, duplicate prevention and human-approval gates.
- Integrated the Claude API with deterministic parsing of identifiers, source-grounding checks on extracted values and
  graceful fallback, so hallucinated invoice data is routed to a human instead of being auto-approved.
- Shipped a management dashboard (success rate, failures, estimated hours saved), automatic daily reports, an
  n8n-compatible webhook, API-key auth, and an automated test suite (175 tests), mailbox intake over IMAP, OCR for scanned invoices and a UI for editing approval rules.
- Built an evaluation harness: 46 hand-labelled documents written to break extraction, per-field accuracy, a confusion matrix, and a replay of every answer through the
  real approval rules that separates mistakes a person would see from "silent errors". It showed that the baseline rules engine let 13 of its 23 mistakes through unseen, and
  led to a check that sends any value not found in the document to a person.
- Added per-value evidence to the review screen: each extracted value is linked to the text that supports it, and values the model could not have read are flagged.
