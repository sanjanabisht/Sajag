import os
import secrets
from datetime import date

import click
from dotenv import load_dotenv
from flask import Flask
from flask_login import LoginManager
from flask_sqlalchemy import SQLAlchemy
from flask_wtf.csrf import CSRFProtect

db = SQLAlchemy()
login_manager = LoginManager()
csrf = CSRFProtect()


def create_app(config=None):
    load_dotenv()
    app = Flask(__name__)
    app.config.update(
        # Without SECRET_KEY in .env a random key is used, so logins reset on restart.
        SECRET_KEY=os.getenv("SECRET_KEY") or secrets.token_hex(32),
        SQLALCHEMY_DATABASE_URI=os.getenv("DATABASE_URL"),
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        # MySQL closes idle connections; these avoid "server has gone away" errors
        SQLALCHEMY_ENGINE_OPTIONS={"pool_pre_ping": True, "pool_recycle": 280},
        SCRAPE_SINCE=os.getenv("SCRAPE_SINCE", "2026-01-01"),
        SCRAPER_CONTACT=os.getenv("SCRAPER_CONTACT", "your-email@example.com"),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        REMEMBER_COOKIE_HTTPONLY=True,
        REMEMBER_COOKIE_SAMESITE="Lax",
        # set COOKIE_SECURE=1 in .env once the site is served over HTTPS
        SESSION_COOKIE_SECURE=os.getenv("COOKIE_SECURE") == "1",
        REMEMBER_COOKIE_SECURE=os.getenv("COOKIE_SECURE") == "1",
    )
    if config:
        app.config.update(config)
    if not app.config.get("SQLALCHEMY_DATABASE_URI"):
        raise RuntimeError(
            "DATABASE_URL is not set. Copy .env.example to .env and set your MySQL URL."
        )

    db.init_app(app)
    csrf.init_app(app)
    login_manager.init_app(app)
    login_manager.login_view = "auth.login"
    login_manager.login_message = "Please log in to continue."
    login_manager.login_message_category = "info"

    from . import models  # noqa: F401  (registers tables and the user loader)
    from .account import bp as account_bp
    from .auth import bp as auth_bp
    from .chat import bp as chat_bp
    from .profile import bp as profile_bp
    from .routes import bp as main_bp
    from .tasks import bp as tasks_bp

    for blueprint in (main_bp, auth_bp, profile_bp, tasks_bp, chat_bp, account_bp):
        app.register_blueprint(blueprint)

    @app.context_processor
    def inject_unread():
        """Unread count for the bell in the sidebar."""
        from flask_login import current_user

        if not current_user.is_authenticated:
            return {}
        from .models import Notification

        return {"unread_count": Notification.query.filter_by(
            user_id=current_user.id, channel="in_app", is_read=False).count()}
    register_cli(app)
    return app


def register_cli(app):
    @app.cli.command("process")
    @click.option("--limit", default=25, help="notices per run")
    @click.option("--retry-failed", is_flag=True)
    @click.option("--no-llm", is_flag=True, help="use rules only")
    def process(limit, retry_failed, no_llm):
        """Read pending notices: extract text, summary, deadline, who it applies to."""
        from pipeline.process import process_pending

        for line in process_pending(app.config["SCRAPER_CONTACT"], limit, retry_failed,
                                    use_llm=not no_llm):
            click.echo(line)

    @app.cli.command("remind")
    def remind():
        """Create deadline reminders and new-notice alerts, then send pending emails."""
        from pipeline.mailer import send_pending, smtp_configured
        from pipeline.notify import queue_deadline_reminders, queue_new_notice_alerts

        click.echo(f"deadline reminders created: {queue_deadline_reminders()}")
        click.echo(f"new-notice alerts created:  {queue_new_notice_alerts()}")
        if smtp_configured():
            sent, failed = send_pending()
            click.echo(f"emails sent: {sent}, failed: {failed}")
        else:
            click.echo("SMTP_* not set in .env, so emails stay pending (in-app alerts still work).")

    @app.cli.command("pipeline")
    @click.option("--limit", default=50, help="notices to read per run")
    def pipeline(limit):
        """One full cycle: scrape, read new notices, remind. Run by hand or on a schedule."""
        from pipeline.runner import run_cycle

        for line in run_cycle(app, limit=limit):
            click.echo(line)
    @app.cli.command("index")
    @click.option("--pages/--no-pages", default=True, help="also fetch the official portal pages")
    def index(pages):
        """Build/refresh the assistant's search index: flask --app run index"""
        from pipeline.knowledge import index_all

        for line in index_all(app.config["SCRAPER_CONTACT"], include_pages=pages):
            click.echo(line)
    @app.cli.command("why")
    @click.argument("email")
    @click.argument("notice_id", type=int)
    def why(email, notice_id):
        """Explain why a notice is (or is not) relevant to a student: flask --app run why EMAIL ID"""
        from scraper.notice_scraper import guess_audience

        from .matching import _clearly_other_batch, relevance, student_admission_year
        from .models import Notice, User

        user = User.query.filter_by(email=email.lower()).first()
        notice = db.session.get(Notice, notice_id)
        if not user or not user.profile or not notice:
            click.echo("Student (with a profile) or notice not found.")
            return
        p = user.profile
        click.echo(f"notice: {notice.title}")
        click.echo(f"stored audience: {notice.audience} | audience from title: {guess_audience(notice.title)}")
        facts = notice.structured_facts if isinstance(notice.structured_facts, dict) else {}
        click.echo(f"status: {notice.processing_status} | read by: {facts.get('source', 'not read')} | "
                   f"audience_type: {facts.get('audience_type')}")
        click.echo(f"needs_verification: {notice.needs_verification} | notes: {notice.verification_notes}")
        for r in notice.applicability:
            click.echo(f"  audience row: course={r.course} sem={r.semester} dept={r.department} "
                       f"inst={r.institution_type} admitted={r.admission_year}")
        click.echo(f"student: {p.course} sem {p.semester}, saved admission_year={p.admission_year}, "
                   f"used admission_year={student_admission_year(p)}")
        click.echo(f"title is for another batch: {_clearly_other_batch(notice, p)}")
        click.echo(f"RESULT: {relevance(notice, p)}")

    @app.cli.command("evaluate")
    @click.argument("gold_file", type=click.Path(exists=True))
    def evaluate(gold_file):
        """Check the matching against answers you wrote by hand: flask --app run evaluate eval/gold.json

        The file lists notices (by part of the title) and, for each, example students and whether
        that student SHOULD see it. 'Possibly relevant' counts as shown."""
        import json
        from types import SimpleNamespace

        from .matching import NOT_MATCHED, relevance
        from .models import Notice

        base = dict(course=None, semester=None, department=None, institution_type=None,
                    admission_year=None, gender=None, category=None, residence=None,
                    has_backlogs=False, family_income_band=None)
        with open(gold_file, encoding="utf-8") as fh:
            gold = json.load(fh)
        total = wrong = hidden_wrongly = shown_wrongly = missing = 0
        for entry in gold:
            notice = (Notice.query.filter(Notice.title.ilike(f"%{entry['title_contains']}%"))
                      .order_by(Notice.published.desc()).first())
            if notice is None:
                missing += 1
                click.echo(f"NOT FOUND: {entry['title_contains']}")
                continue
            for case in entry["cases"]:
                total += 1
                state = relevance(notice, SimpleNamespace(**{**base, **case["profile"]}))
                shown = state != NOT_MATCHED
                if shown != case["should_show"]:
                    wrong += 1
                    hidden_wrongly += case["should_show"] and not shown
                    shown_wrongly += shown and not case["should_show"]
                    click.echo(f"WRONG ({'hidden' if not shown else 'shown'}): {notice.title[:70]} | "
                               f"{case['profile']} -> {state} | {case.get('note', '')}")
        ok = total - wrong
        click.echo(f"\n{ok}/{total} correct"
                   + (f" ({100 * ok / total:.0f}%)" if total else "")
                   + f" | wrongly hidden: {hidden_wrongly} | wrongly shown: {shown_wrongly}"
                   + (f" | notices not found: {missing}" if missing else ""))

    @app.cli.command("feedback")
    @click.option("--limit", default=30)
    def feedback_report(limit):
        """List what students reported as wrong: flask --app run feedback"""
        from .models import NoticeFeedback

        rows = NoticeFeedback.query.order_by(NoticeFeedback.created_at.desc()).limit(limit).all()
        if not rows:
            click.echo("No feedback yet.")
        for r in rows:
            click.echo(f"{r.created_at:%d %b %H:%M} | {r.kind:10} | notice {r.notice_id}: "
                       f"{r.notice.title[:70]}" + (f" | {r.comment}" if r.comment else ""))

    @app.cli.command("check-ai")
    def check_ai():
        """Test the AI settings in .env with one tiny request and print the real error."""
        from pipeline import llm

        click.echo(f"provider: {llm.provider()}")
        if not llm.llm_available():
            click.echo("No AI key found in .env (GEMINI_API_KEY / LLM_API_KEY / ANTHROPIC_API_KEY).")
            return
        try:
            click.echo("reply: " + llm.ask_llm("Reply with the word OK.", "ping", max_tokens=20).strip())
            click.echo("AI is working.")
        except Exception as exc:
            click.echo(f"FAILED: {exc}")

    @app.cli.command("serve")
    @click.option("--hours", type=float, default=None,
                  help="how often to refresh notices (default: SCHEDULE_HOURS or 2)")
    @click.option("--port", default=5000)
    def serve(hours, port):
        """Run the website AND refresh notices in the background every few hours."""
        import logging
        from datetime import datetime, timedelta, timezone

        from apscheduler.schedulers.background import BackgroundScheduler
        from werkzeug.serving import run_simple
        from pipeline.runner import safe_cycle

        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
        hours = hours or float(os.getenv("SCHEDULE_HOURS", "2"))
        scheduler = BackgroundScheduler(timezone=timezone.utc)  # intervals don't need local time; avoids tz lookup errors
        scheduler.add_job(safe_cycle, "interval", args=[app], hours=hours, max_instances=1,
                          coalesce=True, next_run_time=datetime.now(timezone.utc) + timedelta(seconds=15))
        scheduler.start()
        click.echo(f"Website on http://127.0.0.1:{port}  |  notices refresh every {hours:g} h "
                   "(first run in 15 s). Keep this window open.")
        try:
            # not app.run(): Flask ignores it inside CLI commands. No reloader, or the job would run twice.
            run_simple("127.0.0.1", port, app, use_reloader=False, threaded=True)
        finally:
            scheduler.shutdown(wait=False)

    @app.cli.command("init-db")
    def init_db():
        """Create any missing tables in MySQL (existing tables are left alone)."""
        db.create_all()
        click.echo("Tables created.")

    @app.cli.command("scrape")
    @click.option("--since", default=None, help="YYYY-MM-DD (default: SCRAPE_SINCE)")
    def scrape(since):
        """Fetch notices from the university site and store new ones."""
        from scraper.notice_scraper import scrape_all

        since_date = date.fromisoformat(since or app.config["SCRAPE_SINCE"])
        for line in scrape_all(since_date, app.config["SCRAPER_CONTACT"]):
            click.echo(line)
