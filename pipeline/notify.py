"""Create reminder and new-notice notifications. Safe to run repeatedly (dedupe_key is unique)."""
from datetime import date, datetime, timedelta, timezone

from sqlalchemy.exc import IntegrityError

from app import db
from app.matching import RELEVANT, clear_match, relevance
from app.models import Notice, Notification, StudentProfile, StudentTask

REMIND_DAYS = (3, 1, 0)


def _add(user_id, kind, key, title, message, channel, task_id=None, notice_id=None):
    """Insert one notification unless this exact one exists. Returns 1 if created."""
    exists = Notification.query.filter_by(user_id=user_id, dedupe_key=f"{key}:{channel}").first()
    if exists:
        return 0
    n = Notification(user_id=user_id, task_id=task_id, notice_id=notice_id, kind=kind,
                     dedupe_key=f"{key}:{channel}", title=title, message=message, channel=channel,
                     delivery_status="sent" if channel == "in_app" else "pending",
                     sent_at=datetime.now(timezone.utc).replace(tzinfo=None)
                     if channel == "in_app" else None)
    db.session.add(n)
    try:
        db.session.commit()
    except IntegrityError:  # another run created it at the same moment
        db.session.rollback()
        return 0
    return 1


def _both_channels(profile, *args, **kwargs):
    made = _add(*args, channel="in_app", **kwargs)
    if profile.email_reminders:
        made += _add(*args, channel="email", **kwargs)
    return made


def queue_deadline_reminders(today=None):
    today = today or date.today()
    tasks = (StudentTask.query.filter(StudentTask.status == "pending",
                                      StudentTask.due_date >= today,
                                      StudentTask.due_date <= today + timedelta(days=max(REMIND_DAYS)))
             .all())
    made = 0
    for t in tasks:
        notice = db.session.get(Notice, t.notice_id) if t.notice_id else None
        if t.notice_id and (notice is None or notice.processing_status != "done"):
            continue
        caution = bool(notice and notice.needs_verification)  # still remind, but say "check it"
        days = (t.due_date - today).days
        if days not in REMIND_DAYS:
            continue
        profile = StudentProfile.query.filter_by(user_id=t.user_id).first()
        if profile is None:
            continue
        when = "today" if days == 0 else f"in {days} day{'s' if days != 1 else ''}"
        made += _both_channels(
            profile, t.user_id, "deadline_reminder", f"task:{t.id}:{days}d",
            f"Deadline {when}: {t.title}",
            f"Hi {profile.full_name}, \"{t.title}\" is due {when} ({t.due_date:%d %b %Y})."
            + (" This date was read automatically; please check the original notice." if caution else ""),
            task_id=t.id, notice_id=t.notice_id)
    return made


def add_deadline_task(profile, n):
    """Put a notice's confirmed deadline on the student's My Deadlines, once ever (a record is kept,
    so a task the student deleted does not come back). Returns 1 if a task was added."""
    first = _add(profile.user_id, "deadline_added", f"notice:{n.id}:task",
                 f"Added to My Deadlines: {n.title[:120]}",
                 f"\"{(n.required_action or n.title)[:150]}\" is due {n.deadline:%d %b %Y}. "
                 f"It was added to your deadlines automatically.", "in_app", notice_id=n.id)
    if not first:
        return 0
    Notification.query.filter_by(user_id=profile.user_id,
                                 dedupe_key=f"notice:{n.id}:task:in_app").update({"is_read": True})
    db.session.add(StudentTask(user_id=profile.user_id, notice_id=n.id,
                               title=(n.required_action or n.title)[:255], due_date=n.deadline))
    db.session.commit()
    return 1


def queue_new_notice_alerts_and_tasks(days=7, today=None):
    """Alert students about recent notices that match them, and put confirmed deadlines on their
    list. Returns (alerts_created, tasks_created).

    - A relevant notice with a deadline the system confirmed in the notice text (it keeps the
      quoted line as evidence): alert, and add the deadline to My Deadlines (once). Other details
      being unconfirmed does not stop this; an unconfirmed DATE never reaches here at all.
    - A notice that names the student's course/semester but still needs checking: alert with a
      "please verify" line, no automatic deadline.
    - Notices with an unknown audience (for example lists of students) never alert anyone.
    A task is added only in the cycle that creates the alert, so a task the student deleted
    is not added back.
    """
    today = today or date.today()
    since = today - timedelta(days=days)
    notices = (Notice.query.filter(Notice.published >= since, Notice.processing_status == "done",
                                   Notice.audience.in_(["student", "phd"])).all())
    alerts = tasks = 0
    for profile in StudentProfile.query.all():
        for n in notices:
            state = relevance(n, profile)
            if state != RELEVANT and not (state == "possible" and clear_match(n, profile)):
                continue
            extra = f" Deadline: {n.deadline:%d %b %Y}." if n.deadline else ""
            caution = (" Some details could not be confirmed automatically, so please check the "
                       "original notice carefully." if n.needs_verification else "")
            made = _both_channels(
                profile, profile.user_id, "new_notice", f"notice:{n.id}:new",
                f"New notice: {n.title[:150]}",
                f"{n.summary or n.title}{extra}{caution} Original notice: {n.url}", notice_id=n.id)
            alerts += made
            if (made and state == RELEVANT and n.deadline and n.deadline_evidence
                    and n.deadline >= today
                    and not StudentTask.query.filter_by(user_id=profile.user_id, notice_id=n.id).first()):
                db.session.add(StudentTask(user_id=profile.user_id, notice_id=n.id,
                                           title=(n.required_action or n.title)[:255],
                                           due_date=n.deadline))
                db.session.commit()
                tasks += 1
    return alerts, tasks


def queue_new_notice_alerts(days=7, today=None):
    """Compatibility wrapper: returns only the number of alerts created."""
    return queue_new_notice_alerts_and_tasks(days, today)[0]




