"""One full update cycle, used by `flask pipeline` and by the built-in scheduler."""
import logging
from datetime import date

from .mailer import send_pending, smtp_configured
from .notify import queue_deadline_reminders, queue_new_notice_alerts_and_tasks
from .process import process_pending

log = logging.getLogger(__name__)


def run_cycle(app, limit=50, use_llm=True):
    """Scrape, read new notices, create alerts/reminders, send emails. Returns status lines."""
    from scraper.notice_scraper import scrape_all

    lines = []
    with app.app_context():
        since = date.fromisoformat(app.config["SCRAPE_SINCE"])
        contact = app.config["SCRAPER_CONTACT"]
        lines += list(scrape_all(since, contact))
        lines += list(process_pending(contact, limit=limit, use_llm=use_llm))
        try:    # the assistant's search index is optional; a failure here must never stop the cycle
            from pipeline.knowledge import index_all
            lines += list(index_all(contact, include_pages=False if app.config.get("TESTING") else None))
        except Exception as exc:
            lines.append(f"assistant index skipped: {type(exc).__name__}: {str(exc)[:150]}")
        alerts, tasks = queue_new_notice_alerts_and_tasks()
        lines.append(f"new-notice alerts created:  {alerts} (deadlines added to students' lists: {tasks})")
        lines.append(f"deadline reminders created: {queue_deadline_reminders()}")
        if smtp_configured():
            sent, failed = send_pending()
            lines.append(f"emails sent: {sent}, failed: {failed}")
        else:
            lines.append("SMTP_* not set, so emails stay pending (in-app alerts still work).")
    return lines


def safe_cycle(app):
    """Scheduler entry point: a failed cycle is logged and retried next time, never fatal."""
    try:
        for line in run_cycle(app):
            log.info(line)
    except Exception:
        log.exception("update cycle failed; will retry at the next interval")
