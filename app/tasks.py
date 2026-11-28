from datetime import date

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user
from flask_wtf import FlaskForm
from sqlalchemy.exc import IntegrityError
from wtforms import DateField, StringField, SubmitField, TextAreaField
from wtforms.validators import DataRequired, Length, Optional

from . import db
from .models import Notice, NoticeFeedback, Notification, StudentTask, UserNoticeStatus
from .utils import now_utc, profile_required

bp = Blueprint("tasks", __name__)


class TaskForm(FlaskForm):
    title = StringField("What", validators=[DataRequired(), Length(max=255)],
                        filters=[lambda v: v.strip() if isinstance(v, str) else v])
    due_date = DateField("Due date", validators=[Optional()])
    description = TextAreaField("Notes (optional)", validators=[Optional(), Length(max=2000)])
    submit = SubmitField("Add deadline")


def _mine(task_id):
    task = db.session.get(StudentTask, task_id)
    if task is None or task.user_id != current_user.id:
        abort(404)  # also hides other students' task ids
    return task


@bp.route("/tasks", methods=["GET", "POST"])
@profile_required
def list_tasks():
    form = TaskForm()
    if form.validate_on_submit():
        db.session.add(StudentTask(user_id=current_user.id, title=form.title.data,
                                   due_date=form.due_date.data,
                                   description=form.description.data or None))
        db.session.commit()
        flash("Deadline added.", "success")
        return redirect(url_for("tasks.list_tasks"))
    tasks = (StudentTask.query.filter_by(user_id=current_user.id)
             .order_by(StudentTask.status.desc(), StudentTask.due_date.is_(None),
                       StudentTask.due_date).all())
    pending = [t for t in tasks if t.status == "pending"]
    done = [t for t in tasks if t.status == "done"]
    today = date.today()

    # Optional tabs: /tasks?show=upcoming | overdue | done. With no "show" the page is unchanged
    # (everything pending, then completed).
    show = request.args.get("show")
    if show not in ("upcoming", "overdue", "done", "mine"):
        show = None
    overdue = [t for t in pending if t.due_date and t.due_date < today]
    upcoming = [t for t in pending if not (t.due_date and t.due_date < today)]
    mine = [t for t in pending if not t.notice_id]      # tasks the student added themselves
    counts = {"all": len(pending) + len(done), "upcoming": len(upcoming),
              "overdue": len(overdue), "done": len(done), "mine": len(mine)}
    if show == "upcoming":
        pending = upcoming
    elif show == "overdue":
        pending = overdue
    elif show == "mine":
        pending = mine
    elif show == "done":
        pending = []
    return render_template("tasks.html", form=form, pending=pending, done=done,
                           today=today, show=show, counts=counts)


@bp.route("/tasks/<int:task_id>/toggle", methods=["POST"])
@profile_required
def toggle(task_id):
    task = _mine(task_id)
    task.status = "pending" if task.status == "done" else "done"
    task.completed_at = now_utc() if task.status == "done" else None
    db.session.commit()
    return redirect(url_for("tasks.list_tasks"))


@bp.route("/tasks/<int:task_id>/delete", methods=["POST"])
@profile_required
def delete(task_id):
    db.session.delete(_mine(task_id))
    db.session.commit()
    flash("Task deleted.", "info")
    return redirect(url_for("tasks.list_tasks"))


@bp.route("/notices/<int:notice_id>/task", methods=["POST"])
@profile_required
def add_from_notice(notice_id):
    notice = db.session.get(Notice, notice_id) or abort(404)
    db.session.add(StudentTask(user_id=current_user.id, notice_id=notice.id,
                               title=(notice.required_action or notice.title)[:255],
                               due_date=notice.deadline))
    try:
        db.session.commit()
        flash("Added to My Deadlines.", "success")
    except IntegrityError:  # unique (user, notice): already added
        db.session.rollback()
        flash("This notice is already in your deadlines.", "info")
    back = request.form.get("back", "")
    return redirect(back if back.startswith("/") and not back.startswith("//")
                    else url_for("main.notice_detail", notice_id=notice_id))


@bp.route("/notices/<int:notice_id>/applies", methods=["POST"])
@profile_required
def applies_to_me(notice_id):
    """The student says a 'possibly relevant' notice applies to them. It then counts as relevant and
    its deadline (if any) goes on My Deadlines, so reminders work. 'undo' reverses the mark."""
    notice = db.session.get(Notice, notice_id) or abort(404)
    mark = NoticeFeedback.query.filter_by(user_id=current_user.id, notice_id=notice_id, kind="applies")
    if request.form.get("undo"):
        mark.delete()
        removed = StudentTask.query.filter_by(user_id=current_user.id, notice_id=notice_id,
                                              status="pending").delete()   # its deadline goes too
        flash("Okay, this notice is back to 'possibly relevant'."
              + (" Its deadline was removed from My Deadlines." if removed else ""), "info")
    else:
        if not mark.first():
            db.session.add(NoticeFeedback(user_id=current_user.id, notice_id=notice_id, kind="applies"))
        NoticeFeedback.query.filter_by(user_id=current_user.id, notice_id=notice_id,
                                       kind="not_for_me").delete()
        status = db.session.get(UserNoticeStatus, (current_user.id, notice_id))
        if status is not None:
            status.is_dismissed = False
        added = False
        if (notice.deadline and notice.deadline >= date.today() and not
                StudentTask.query.filter_by(user_id=current_user.id, notice_id=notice_id).first()):
            from pipeline.notify import _add
            _add(current_user.id, "deadline_added", f"notice:{notice_id}:task",   # remembers it, so a
                 f"Added to My Deadlines: {notice.title[:120]}", "Added by you.",  # deleted task stays
                 "in_app", notice_id=notice_id)                                    # deleted
            Notification.query.filter_by(user_id=current_user.id,
                                         dedupe_key=f"notice:{notice_id}:task:in_app").update({"is_read": True})
            db.session.add(StudentTask(user_id=current_user.id, notice_id=notice_id,
                                       title=(notice.required_action or notice.title)[:255],
                                       due_date=notice.deadline))
            added = True
        flash("Marked as relevant to you." + (" Its deadline is now in My Deadlines." if added else ""),
              "success")
    db.session.commit()
    from flask import g
    g.__dict__.pop("_applies_cache", None)        # the next relevance check re-reads the mark
    back = request.form.get("back", "")
    return redirect(back if back.startswith("/") and not back.startswith("//")
                    else url_for("main.notice_detail", notice_id=notice_id))