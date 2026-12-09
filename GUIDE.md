# Handoff AI: setup and run guide

Time needed: about 10 minutes. You need Python 3.11 or newer. Node.js is only needed if you want to edit the UI.

## 1. Unzip and open a terminal

```
unzip handoff.zip
cd handoff
```

## 2. Run it (no API key needed)

Mac or Linux:
```
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.asgi:app --port 8000
```

Windows (PowerShell):
```
py -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app.asgi:app --port 8000
```

Open http://localhost:8000. The top bar says "Built-in rules engine". That is the free mode: it reads emails and invoices with rules, no AI key.

## 3. Try the demo (2 minutes)

1. Click **Load demo data**. It runs 5 sample emails and 5 sample invoices.
2. **Overview**: the big number is how many runs are waiting for you. Charts show runs and time saved per day.
3. **Approvals**: pick the Skyline invoice (AED 12,600). Original on the left, what the AI found on the right. Type your name, click **Approve**. Press J or K to move through the queue.
4. Open the complaint email, then **Reject** it with a note.
5. **Runs**: search for "Skyline". Open run #8: it shows **Duplicate blocked** because it is the same invoice resent.
6. Open the run with bad totals (Desert Print House). It stopped at Validate with a clear reason. Click **Retry** to see it fail the same way, since the data is wrong.
7. **Run workflow** (top right): drag a .txt email onto the drop zone, or paste text, then run.
8. **Records** shows contacts, tasks, invoices and notifications created. **Daily report** has a copy button.

## 4. Turn on real Claude (optional)

1. Create a key at https://console.anthropic.com.
2. Copy the settings file and edit it:
   ```
   cp .env.example .env
   ```
   Uncomment `ANTHROPIC_API_KEY=sk-ant-...` and paste your key.
3. Restart the server (Ctrl+C, then the uvicorn command again).
4. The top bar should now say **Claude (model name)**.
5. Load demo data again on a fresh database (delete `handoff.db`), and compare the "What the AI found" panels with step 3. If a field looks wrong, note the run number.

Handoff checks every value Claude returns against the original text. If Claude invents something, the run falls back to the rules engine and low confidence is shown.

## 4b. Read your inbox (optional)

1. In `.env`, set `IMAP_HOST=imap.gmail.com`, `IMAP_USER=you@gmail.com` and `IMAP_PASSWORD=` a Gmail app password (Google Account, Security, 2-Step Verification, App passwords).
2. Restart the server and open **Settings**. The Mailbox card shows when it last checked. Click **Check now** to try it right away.
3. Send yourself an email, or an email with a PDF invoice attached. It becomes a run within a minute.

Only unread mail from the last two days is read, and mail is marked read only after Handoff has handled it.

## 4c. Change the approval rules

Open **Settings**, change a threshold (for example invoices above 5,000 instead of 1,000), and click **Save changes**. New runs use it at once. **Reset to defaults** undoes your edits.

## 4d. Scanned PDFs

Scanned invoices are read with OCR. Locally, install Tesseract once: `brew install tesseract` (Mac) or `sudo apt install tesseract-ocr` (Linux). On Windows install it from https://github.com/UB-Mannheim/tesseract/wiki and add it to PATH. Docker and Render already include it. Try `samples/pdf/palm_logistics_scanned.pdf`.

## 4e. See where the AI got each value

Open any run or approval. Next to the original text is a list of what the AI found. Click a value (or tab to it) and the matching text lights up on the left.
Each value is labelled "In the document", "Backed by wording", "AI judgement", "Not in the document" or "Not found". "Not in the document" means the AI
returned something that is not in the text, so check it before approving. Handoff holds such an invoice for approval on its own, whatever the total, and the reason says which values; you can switch this rule off in Settings.

## 4f. Measure the AI

Click **AI evaluation** in the sidebar. It scores the engine on 46 documents whose correct answers were written by hand, and shows how often it was right,
what happened to its mistakes (stopped by a check, sent to a person, or went straight through unseen), and which kinds of document it struggles with.
To add Claude to the page (you need an API key, and it makes 46 small API calls):

```
ANTHROPIC_API_KEY=your-key python -m app.evals --engine anthropic --save
```

Then reload the page; the rules engine and Claude appear side by side. Do this before you demo Claude live, so you know what it does on these documents.

## 5. Run with Docker (optional)

```
echo "POSTGRES_PASSWORD=$(openssl rand -hex 16)" >> .env
docker compose up --build
```
Open http://localhost:8000. This starts the app together with a Postgres database. The first line makes a random database password and saves it in `.env`. No password is shipped with the project, and `docker compose` refuses to start without one.

The app image on its own (the one Render builds) has been built and run with a custom `PORT`: it starts, loads the sample data in demo mode,
runs as a non-root user and reads scanned PDFs with OCR. The Postgres setup in `docker-compose.yml` has also been run end to end: the app and Postgres start, the demo data loads into Postgres, and the app
connects with the generated password while the old default is refused. To try just the image with a throwaway SQLite file:

```
docker build -t handoff .
docker run --rm -p 8000:8000 -e DEMO_MODE=true handoff
```

## 6. Run the tests

```
pip install -r requirements-dev.txt
pytest -q
```
Expected: all tests pass (OCR tests are skipped if Tesseract is not installed).

## 7. Edit the UI (optional)

```
cd frontend
npm install
npm run dev        # live preview at http://localhost:5173 (needs the Python server running)
npm run build      # writes the finished app into ../app/static
npm test
```

## 8. Put it on GitHub

```
git init
git add .
git commit -m "Handoff AI"
```
Create an empty repo on github.com, then run the `git remote add origin ...` and `git push -u origin main` lines GitHub shows you. Never commit your `.env` file (it is already in `.gitignore`).

## Troubleshooting

- **Port already in use**: use `--port 8001` and open that port.
- **`pip` not found**: use `python3 -m pip install -r requirements.txt`.
- **Blank page**: make sure you ran uvicorn from inside the `handoff` folder.
- **"Unauthorized" popup**: you set an `API_KEY` in `.env`. Click **API key** in the sidebar and enter it.
- **Want a clean slate**: stop the server, delete `handoff.db`, start again.

## What to say in an interview

- It turns messy emails and invoices into CRM records and approvals.
- Risky items (big invoices, complaints) pause for a person; everything else runs on its own.
- Runs are resumable, steps retry with backoff, and a duplicate invoice cannot be saved twice.
- It works without any AI key, and Claude outputs are checked against the source text.

## Deploy a public demo on Render

1. Push the project to GitHub (section 8).
2. Sign up at https://render.com with your GitHub account.
3. Click **New**, then **Blueprint**, and choose your handoff repo. Render reads `render.yaml`.
4. When asked for `ANTHROPIC_API_KEY`, paste your key, or leave it blank to use the built-in rules engine.
   If you paste one, also set a monthly spend limit on that key in the Anthropic console.
5. Click **Apply**. The first build takes a few minutes.
6. Open the `https://handoff-xxxx.onrender.com` link Render gives you. The sample runs are already loaded.
7. Check the proxy setting (see "Hosting a public demo" in the README): run the two `curl .../api/whoami` commands and
   confirm `client_ip` is your own address both times.
8. Put the link in your README and CV.

Notes:
- The demo is switched on by `DEMO_MODE=true` in `render.yaml`: rate limits, a daily cap on AI calls, input caps, no mailbox and a
  wipe-and-reload every 12 hours. All of it is explained in the README.
- It uses a throwaway SQLite file instead of Postgres, so nothing expires. Free web services sleep after 15 minutes without
  traffic, so the first visit can take up to a minute, and each wake-up starts from a fresh set of sample runs.
- Visitors share one workspace. Do not use this setup for real data: remove `DEMO_MODE`, add a Postgres database and set `DATABASE_URL`.
