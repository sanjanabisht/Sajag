
import os
from datetime import date, timedelta

from flask import (Blueprint, abort, flash, jsonify, redirect, render_template, request,
                   url_for)
from flask_login import current_user
from sqlalchemy import or_
from sqlalchemy.orm import selectinload

from . import db
from .matching import LABELS, NOT_MATCHED, POSSIBLE, RELEVANT, relevance,_confirmed_ids

from .models import (Notice, NoticeApplicability, NoticeFeed, NoticeFeedback, Notification,
                     StudentTask, UserNoticeStatus)
from .profile import semester_check_due
from .utils import now_utc, profile_required

bp = Blueprint("main", __name__)

CATEGORIES = ["examination", "scholarship", "academic", "placement", "admission", "event",
              "general"]
VISIBLE_DAYS = int(os.getenv("NOTICE_VISIBLE_DAYS", "30"))  # how long a notice stays on a student's lists
RECENT_WINDOW = 200  # notices scored per page load; plenty for one year of one university


def student_notices(profile):
    """Notices a student could care about (hides recruitment/vendor, and Ph.D.-only for others)."""
    audiences = ["student", "phd"] if profile.course == "Ph.D." else ["student"]
    return (Notice.query.filter(Notice.audience.in_(audiences))
            .options(selectinload(Notice.applicability), selectinload(Notice.eligibility)))


def within_window(query, today=None):
    """Student-facing lists show a notice for VISIBLE_DAYS after it is published, or while its
    deadline is still ahead. Older notices stay in the database (the chatbot, saved notices and
    direct links still reach them); they just stop crowding the lists."""
    today = today or date.today()
    return query.filter(or_(Notice.published >= today - timedelta(days=VISIBLE_DAYS),
                            Notice.deadline >= today))


def _status(notice_id):
    return db.session.get(UserNoticeStatus, (current_user.id, notice_id))


def _saved_ids():
    return {s.notice_id for s in UserNoticeStatus.query.filter_by(user_id=current_user.id,
                                                                  is_saved=True)}


def _dismissed_ids():
    """Notices this student said are not meant for them: kept out of their lists."""
    return {s.notice_id for s in UserNoticeStatus.query.filter_by(user_id=current_user.id,
                                                                  is_dismissed=True)}


# ------------------------------------------------------------ landing / dashboard
@bp.route("/")
def index():
    if not current_user.is_authenticated:
        return render_template("landing.html")
    if current_user.profile is None:
        return redirect(url_for("profile.edit"))
    return dashboard()


def dashboard():
    profile, today = current_user.profile, date.today()
    recent = (within_window(student_notices(profile)).order_by(Notice.published.desc(), Notice.id.desc())
              .limit(RECENT_WINDOW).all())
    hidden = _dismissed_ids()
    # a notice whose deadline the student marked done is finished business: it leaves the dashboard
    # and the count (marking the task pending again brings it back)
    finished = {t.notice_id for t in StudentTask.query.filter_by(user_id=current_user.id, status="done")
                if t.notice_id}
    scored = [(n, relevance(n, profile)) for n in recent if n.id not in hidden and n.id not in finished]
    relevant = [n for n, r in scored if r == RELEVANT]
    # a confirmed deadline on a relevant notice goes on the student's list as soon as they look
    # (once per notice: a task the student deletes stays deleted)
    from pipeline.notify import add_deadline_task
    for n in relevant:
        if (n.deadline and n.deadline >= today and n.deadline_evidence
                and not StudentTask.query.filter_by(user_id=current_user.id, notice_id=n.id).first()):
            add_deadline_task(profile, n)
    # every confirmed-relevant notice is listed (so the list agrees with the count above it); the
    # "possibly relevant" ones follow, and the list is capped at 8 only when there are fewer relevant ones
    matched = [(n, r) for n, r in scored if r in (RELEVANT, POSSIBLE)]
    matched.sort(key=lambda x: x[1] != RELEVANT)          # stable: relevant first, newest first inside each
    recommended = matched[:max(8, len(relevant))]

    tasks = (StudentTask.query.filter_by(user_id=current_user.id, status="pending")
             .order_by(StudentTask.due_date.is_(None), StudentTask.due_date).all())
    # every deadline still ahead (not only the next 14 days), nearest first; the page lists the first 5
    # (a task from a notice the student said is not meant for them stays on My Deadlines but is not promoted here)
    soon = [t for t in tasks if t.due_date and t.due_date >= today and t.notice_id not in hidden]
    overdue = [t for t in tasks if t.due_date and t.due_date < today]
    tasked = {t.notice_id for t in tasks if t.notice_id}
    # relevant notices with a future deadline the student hasn't turned into a task yet
    upcoming = [n for n in relevant if n.deadline and n.deadline >= today and n.id not in tasked
                and n.deadline_evidence]   # only a date quoted from the notice is promoted as a deadline

    # the count is CONFIRMED relevant notices only; "possibly relevant" ones are listed below it
    # "deadlines" counts every pending deadline: the ones still ahead and the ones already missed
    stats = {"relevant": len(relevant), "deadlines": len(soon) + len(overdue), "pending": len(tasks),
             "overdue": len(overdue), "saved": len(_saved_ids())}
    # "Due soon" shows only the nearest deadline day, with every deadline that falls on that day;
    # the card above counts them all and links to My Deadlines
    dates = [t.due_date for t in soon] + [n.deadline for n in upcoming]
    nearest = min(dates) if dates else None
    due_soon = [t for t in soon if t.due_date == nearest]
    due_soon_notices = sorted((n for n in upcoming if n.deadline == nearest), key=lambda n: n.id)
    return render_template(
        "dashboard.html", stats=stats, soon=due_soon, overdue=overdue[:5],
        upcoming=due_soon_notices, recommended=recommended,
        latest=[(n, r) for n, r in scored if r != NOT_MATCHED][:8], saved=_saved_ids(), labels=LABELS, today=today,
        check_semester=semester_check_due(profile, now_utc()))


# ------------------------------------------------------------------ all notices
def _filtered(profile):
    a = request.args
    query = student_notices(profile)
    if a.get("older") != "1" and not a.get("since"):
        query = within_window(query)
    q = a.get("q", "").strip()
    if q:
        like = "%" + q.replace("%", r"\%").replace("_", r"\_") + "%"
        query = query.filter(Notice.title.like(like, escape="\\"))
    if a.get("category") in CATEGORIES:
        query = query.filter(Notice.category == a["category"])
    if a.get("course"):
        query = query.filter(Notice.applicability.any(or_(NoticeApplicability.course == a["course"],
                                                           NoticeApplicability.course.is_(None))))
    if a.get("semester", type=int):
        query = query.filter(Notice.applicability.any(or_(
            NoticeApplicability.semester == a.get("semester", type=int),
            NoticeApplicability.semester.is_(None))))
    if a.get("since"):
        try:
            query = query.filter(Notice.published >= date.fromisoformat(a["since"]))
        except ValueError:
            pass
    return query.order_by(Notice.published.desc(), Notice.id.desc())


@bp.route("/notices")
@profile_required
def notices():
    profile = current_user.profile
    query = _filtered(profile)
    only_mine = request.args.getlist("mine")[-1:] != ["0"]   # default: only notices for this student
    if only_mine:
        # relevance is computed in Python, so filter within the newest window
        items = [(n, relevance(n, profile)) for n in query.limit(RECENT_WINDOW).all()]
        hidden = _dismissed_ids()
        items = [(n, r) for n, r in items if r in (RELEVANT, POSSIBLE) and n.id not in hidden]
        return render_template("notices.html", items=items, pagination=None, saved=_saved_ids(),
                               labels=LABELS, categories=CATEGORIES, args=request.args,
                               qs={}, only_mine=True)
    page = request.args.get("page", 1, type=int)
    pagination = query.paginate(page=page, per_page=20, error_out=False)
    items = [(n, relevance(n, profile)) for n in pagination.items]
    qs = {k: v for k, v in request.args.items() if k != "page"}
    return render_template("notices.html", items=items, pagination=pagination, saved=_saved_ids(),
                           labels=LABELS, categories=CATEGORIES, args=request.args, qs=qs,
                           only_mine=False)


@bp.route("/notices/<int:notice_id>")
@profile_required
def notice_detail(notice_id):
    notice = db.session.get(Notice, notice_id) or abort(404)
    status = _status(notice_id)
    if status is None:
        status = UserNoticeStatus(user_id=current_user.id, notice_id=notice_id)
        db.session.add(status)
    if not status.is_read:
        status.is_read, status.read_at = True, now_utc()
    db.session.commit()
    task = StudentTask.query.filter_by(user_id=current_user.id, notice_id=notice_id).first()
    return render_template("notice_detail.html", n=notice, status=status, task=task,
                           confirmed=notice_id in _confirmed_ids(current_user.id),
                           rel=relevance(notice, current_user.profile), labels=LABELS,
                           NOT_MATCHED=NOT_MATCHED)

@bp.route("/notices/<int:notice_id>/feedback", methods=["POST"])
@profile_required
def feedback(notice_id):
    """'Not meant for me' hides the notice from this student's lists; 'wrong info' just records it.
    Both are stored so recurring mistakes can be found and fixed."""
    db.session.get(Notice, notice_id) or abort(404)
    kind = request.form.get("kind")
    status = _status(notice_id)
    if status is None:
        status = UserNoticeStatus(user_id=current_user.id, notice_id=notice_id)
        db.session.add(status)
    if kind == "undo":
        status.is_dismissed = False
        NoticeFeedback.query.filter_by(user_id=current_user.id, notice_id=notice_id,
                                       kind="not_for_me").delete()
        flash("Okay, this notice will show in your lists again.", "success")
    elif kind in ("not_for_me", "wrong_info"):
        if kind == "not_for_me":
            status.is_dismissed = True
        if not NoticeFeedback.query.filter_by(user_id=current_user.id, notice_id=notice_id,
                                              kind=kind).first():
            db.session.add(NoticeFeedback(user_id=current_user.id, notice_id=notice_id, kind=kind,
                                          comment=(request.form.get("comment") or "").strip()[:500] or None))
        flash("Thanks, we will use this to improve." if kind == "wrong_info"
              else "Got it. We will hide this notice from your lists.", "success")
    else:
        abort(400)
    db.session.commit()
    return redirect(url_for("main.notice_detail", notice_id=notice_id))


@bp.route("/notices/<int:notice_id>/save", methods=["POST"])
@profile_required
def toggle_save(notice_id):
    db.session.get(Notice, notice_id) or abort(404)
    status = _status(notice_id)
    if status is None:
        status = UserNoticeStatus(user_id=current_user.id, notice_id=notice_id)
        db.session.add(status)
    status.is_saved = not bool(status.is_saved)
    status.saved_at = now_utc() if status.is_saved else None
    db.session.commit()
    flash("Notice saved." if status.is_saved else "Removed from saved notices.", "success")
    return redirect(request.form.get("back") if _local(request.form.get("back"))
                    else url_for("main.notice_detail", notice_id=notice_id))


def _local(target):
    return bool(target) and target.startswith("/") and not target.startswith("//") \
        and "\\" not in target


@bp.route("/saved")
@profile_required
def saved():
    rows = (db.session.query(Notice, UserNoticeStatus)
            .join(UserNoticeStatus, UserNoticeStatus.notice_id == Notice.id)
            .filter(UserNoticeStatus.user_id == current_user.id, UserNoticeStatus.is_saved)
            .order_by(UserNoticeStatus.saved_at.desc()).all())
    return render_template("saved.html", rows=rows)


# -------------------------------------------------------------------------- API
@bp.route("/api/notices")
def api_notices():
    audience = request.args.get("audience", "student")
    query = Notice.query
    if audience != "all":
        query = query.filter(Notice.audience == audience)
    feed = request.args.get("feed", "")
    if feed:
        query = query.join(NoticeFeed).filter(NoticeFeed.feed == feed)
    q = request.args.get("q", "").strip()
    if q:
        like = "%" + q.replace("%", r"\%").replace("_", r"\_") + "%"
        query = query.filter(Notice.title.like(like, escape="\\"))
    rows = query.order_by(Notice.published.desc(), Notice.id.desc()).limit(50).all()
    return jsonify([n.to_dict() for n in rows])