"""Send pending email notifications through SMTP (for example a Gmail app password)."""
import logging
import os
import smtplib
from datetime import datetime, timezone
from email.message import EmailMessage

from app import db
from app.models import Notification, User

log = logging.getLogger(__name__)


def smtp_configured():
    return bool(os.getenv("SMTP_HOST") and os.getenv("SMTP_USER") and os.getenv("SMTP_PASSWORD"))


def send_pending(limit=100, smtp_factory=None):
    """Send pending email notifications. Returns (sent, failed). No SMTP settings: sends nothing."""
    if not smtp_configured() and smtp_factory is None:
        return 0, 0
    pending = (Notification.query.filter_by(channel="email", delivery_status="pending")
               .order_by(Notification.id).limit(limit).all())
    if not pending:
        return 0, 0
    sent = failed = 0
    sender = os.getenv("SMTP_FROM") or os.getenv("SMTP_USER", "noreply@example.com")
    factory = smtp_factory or (lambda: smtplib.SMTP(os.environ["SMTP_HOST"],
                                                    int(os.getenv("SMTP_PORT", "587")), timeout=30))
    try:
        server = factory()
        if smtp_factory is None:
            server.starttls()
            server.login(os.environ["SMTP_USER"], os.environ["SMTP_PASSWORD"])
    except Exception:
        log.exception("could not connect to the mail server")
        return 0, 0  # leave everything pending, retry next run
    try:
        for n in pending:
            user = db.session.get(User, n.user_id)
            msg = EmailMessage()
            msg["Subject"], msg["From"], msg["To"] = n.title, sender, user.email
            msg.set_content(n.message + "\n\nYou get this because email reminders are on in your "
                            "NoticeIQ profile. Always check the original notice.")
            try:
                server.send_message(msg)
                n.delivery_status, n.sent_at = "sent", datetime.now(timezone.utc).replace(tzinfo=None)
                sent += 1
            except Exception:
                log.exception("send failed for notification %s", n.id)
                n.delivery_status = "failed"
                failed += 1
            db.session.commit()
    finally:
        try:
            server.quit()
        except Exception:
            pass
    return sent, failed
