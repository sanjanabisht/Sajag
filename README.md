# University Notice Assistant (Flask + MySQL)

Collects public notices from the J.C. Bose UST, YMCA website (no public API exists, so the
scraper reads the three notice pages' HTML tables) and shows them in a Flask/Jinja dashboard.

## Setup

```bash
python -m venv venv
venv\Scripts\activate            # Windows   (Linux/macOS: source venv/bin/activate)
pip install -r requirements.txt
```

1. Create the database and user in MySQL (see `schema.sql`, run it in MySQL Workbench).
   Then either run `schema_full.sql` (all 13 tables) **or** use `init-db` below, not both.
2. Copy `.env.example` to `.env` and set `DATABASE_URL`.
3. Create the tables and run the first scrape:

```bash
flask --app run init-db
flask --app run scrape                       # notices since SCRAPE_SINCE (default 2026-01-01)
flask --app run scrape --since 2026-09-01    # only newer ones
flask --app run run                          # open http://127.0.0.1:5000
```

Run `pytest` to check the parser and database logic (uses an in-memory DB, no MySQL needed).

## Accounts and profiles

- `/register`: email + password (+ consent). The password is stored only as a hash.
- `/profile`: right after registering, the student fills in personal and academic details
  (name, gender, optional category / income, institution type, course, department, semester,
  admission year, residence, backlogs, email reminder preference). Every field is there
  because a real notice type depends on it. It is saved in the `student_profiles` table and
  can be edited later from "My profile".
- `/login`, `/logout`. Forms are CSRF-protected and `?next=` redirects stay on this site.
- `init-db` only creates tables that don't exist yet. It never changes an existing table.
  **If you created `student_profiles` from an earlier version of this project**, the old table
  still has the removed columns, and some of them are `NOT NULL`, so saving a profile will
  fail with "Field 'date_of_birth' doesn't have a default value". Fix it in MySQL Workbench:

  ```sql
  USE notice_assistant;
  -- no real data yet? simplest: drop it, then run `flask --app run init-db` again
  DROP TABLE student_profiles;

  -- or keep the existing rows and just drop the unused columns
  ALTER TABLE student_profiles
    DROP COLUMN date_of_birth, DROP COLUMN phone, DROP COLUMN home_state,
    DROP COLUMN is_pwd, DROP COLUMN institute_name, DROP COLUMN roll_number,
    DROP COLUMN university_reg_no, DROP COLUMN backlog_count,
    DROP COLUMN interests;
  ```

  For future column changes, use Flask-Migrate so you don't edit tables by hand.
- Set `SECRET_KEY` in `.env` (a random one is used otherwise, which logs everyone out on every
  restart) and `COOKIE_SECURE=1` once the site is served over HTTPS.
- The category and income fields are optional and sensitive. Don't commit real student data
  to GitHub, and use fake data in screenshots and your demo.

## Layout

```
app/        Flask app: models.py (MySQL tables), forms.py, auth.py, profile.py,
            routes.py, choices.py (dropdown options), templates/, static/
scraper/    notice_scraper.py: fetch, parse, save
tests/      offline tests
run.py      entry point
```

## Notes

- Sources are listed in `scraper/notice_scraper.py` (`NOTICE_SOURCES`). The scraper checks
  `robots.txt`, waits 2 seconds between requests and retries on temporary errors.
  Please get your guide's or the university's OK before scraping regularly.
- A notice is unique by URL + date, because the university sometimes re-uploads a file under
  the same link on a later date.
- `audience` (student / phd / recruitment / vendor) is a keyword heuristic used to hide
  notices that most students don't need. Check it against your hand-labelled sample.
- Scheduling: run `flask --app run scrape` every 1-3 hours with Windows Task Scheduler,
  cron, or APScheduler.
- If the table selector in `parse_notices` finds 0 rows on the live site, open the page's HTML
  in your browser's inspector and adjust it.

## Pages and the pipeline

Pages: `/` (landing, or dashboard when logged in), `/notices`, `/notices/<id>`, `/tasks`,
`/saved`, `/chat`, `/notifications`, `/profile`, `/settings`.

```bash
flask --app run scrape      # 1. collect notices
flask --app run process     # 2. read PDFs: summary, deadline, who it applies to
flask --app run remind      # 3. alerts + deadline reminders (+ emails if SMTP_* is set)
flask --app run pipeline    # all three in one go; schedule this every 1-3 hours
```

- Without `ANTHROPIC_API_KEY` the processor uses rules only (works, but simpler summaries).
  With a key, the LLM output is validated, and a deadline is accepted only if that date is
  written in the notice.
- Scanned/image notices are marked "skipped" (no OCR yet) and shown with a "check the original" note.
- Not built yet: calendar view, admin page, forgot-password, email verification.

## Keeping notices up to date (built in)

```bash
flask --app run serve            # website + automatic refresh every SCHEDULE_HOURS (default 2)
flask --app run serve --hours 1  # refresh every hour
```

`serve` starts the site and, in the background, runs the whole cycle (scrape, read new notices,
reminders, emails) 15 seconds after start and then every few hours. A failed cycle (for example
the university site is down) is logged and retried next time. It only runs while this window is
open and the computer is on; for 24/7 use, host it on an always-on server.

The chatbot searches **every notice in the database**, not just recent ones. To load older notices,
set `SCRAPE_SINCE` in `.env` (for example `2025-01-01`) and run `flask --app run pipeline --limit 500`
once. Notices that are not read yet are answered from their title only.

## How notices are read (accuracy)

1. **Text layer first** (PyMuPDF). If it is empty or garbled (scans, or Hindi typed in legacy fonts
   that comes out as junk like `fo'ofo|ky;`), the pages are **OCR'd** with Tesseract.
2. **Rules** find course, semester and deadline. A deadline counts only when a date follows a phrase
   like "last date" or "on or before". The line it came from is stored (`deadline_evidence`) and shown
   to students.
3. **AI (optional, `ANTHROPIC_API_KEY`)** writes the summary and who-it-applies-to. Its deadline is
   used only if its quote is really in the notice and contains the date; a summary containing a number
   that isn't in the notice is dropped. A scan Tesseract can't read is sent to the AI as a PDF.
4. Without an AI key there is **no prose summary** (the title is the official one); the card shows
   facts only, e.g. "Examination notice for MCA, semester 2. Deadline: 14 Nov 2026."
5. Anything uncertain sets "verify" and the student is pointed to the original notice.

Install Tesseract for OCR (Windows): https://github.com/UB-Mannheim/tesseract/wiki, tick
"Hindi" under additional language data, and let it add itself to PATH. Without it, scans are skipped
(or sent to the AI if a key is set).

### Upgrading an existing database
```sql
USE notice_assistant;
ALTER TABLE notices
  ADD COLUMN deadline_evidence TEXT NULL AFTER deadline,
  ADD COLUMN extraction_method VARCHAR(10) NULL AFTER deadline_evidence;
-- re-read every notice with the new reader (clears the old, inaccurate summaries):
UPDATE notices SET processing_status = 'pending';
```
Then `pip install -r requirements.txt` and `flask --app run pipeline --limit 500`.
