from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user, logout_user
from flask_wtf import FlaskForm
from wtforms import BooleanField, PasswordField, SubmitField
from wtforms.validators import DataRequired, EqualTo, Length

from . import db
from .models import Notification
from .utils import profile_required

bp = Blueprint("account", __name__)


class PasswordForm(FlaskForm):
    current = PasswordField("Current password", validators=[DataRequired()])
    new = PasswordField("New password", validators=[DataRequired(), Length(min=8, max=128,
                        message="Use at least 8 characters.")])
    confirm = PasswordField("Confirm new password", validators=[DataRequired(),
                            EqualTo("new", message="Passwords do not match.")])
    submit = SubmitField("Change password")


class RemindersForm(FlaskForm):
    email_reminders = BooleanField("Email me about deadlines and relevant notices")
    submit = SubmitField("Save")


class DeleteForm(FlaskForm):
    password = PasswordField("Your password", validators=[DataRequired()])
    submit = SubmitField("Delete my account")


@bp.route("/notifications")
@profile_required
def notifications():
    q = Notification.query.filter_by(user_id=current_user.id, channel="in_app")
    starred_count = q.filter_by(is_starred=True).count()
    show = "starred" if request.args.get("show") == "starred" else None
    if show:
        q = q.filter_by(is_starred=True)
    rows = q.order_by(Notification.created_at.desc(), Notification.id.desc()).limit(100).all()
    return render_template("notifications.html", rows=rows, show=show, starred_count=starred_count)


@bp.route("/notifications/<int:nid>/star", methods=["POST"])
@profile_required
def toggle_star(nid):
    n = db.session.get(Notification, nid)
    if n is not None and n.user_id == current_user.id:
        n.is_starred = not n.is_starred
        db.session.commit()
    return redirect(url_for("account.notifications", show=request.form.get("show") or None))

@bp.route("/notifications/read", methods=["POST"])
@profile_required
def mark_all_read():
    Notification.query.filter_by(user_id=current_user.id, channel="in_app", is_read=False) \
        .update({"is_read": True})
    db.session.commit()
    return redirect(url_for("account.notifications"))


@bp.route("/notifications/<int:nid>/read", methods=["POST"])
@profile_required
def mark_read(nid):
    n = db.session.get(Notification, nid)
    if n is not None and n.user_id == current_user.id:
        n.is_read = True
        db.session.commit()
        if n.notice_id:
            return redirect(url_for("main.notice_detail", notice_id=n.notice_id))
    return redirect(url_for("account.notifications"))


@bp.route("/settings", methods=["GET", "POST"])
@profile_required
def settings():
    pw, rem, dele = PasswordForm(prefix="pw"), RemindersForm(prefix="rem"), DeleteForm(prefix="del")
    profile = current_user.profile
    if not rem.is_submitted():
        rem.email_reminders.data = profile.email_reminders

    if pw.submit.data and pw.validate_on_submit():
        if not current_user.check_password(pw.current.data):
            pw.current.errors.append("Wrong password.")
        else:
            current_user.set_password(pw.new.data)
            db.session.commit()
            flash("Password changed.", "success")
            return redirect(url_for("account.settings"))
    elif rem.submit.data and rem.validate_on_submit():
        profile.email_reminders = rem.email_reminders.data
        db.session.commit()
        flash("Reminder preference saved.", "success")
        return redirect(url_for("account.settings"))
    elif dele.submit.data and dele.validate_on_submit():
        if not current_user.check_password(dele.password.data):
            dele.password.errors.append("Wrong password.")
        else:
            db.session.delete(current_user._get_current_object())
            db.session.commit()
            logout_user()
            flash("Your account and all its data were deleted.", "info")
            return redirect(url_for("main.index"))
    return render_template("settings.html", pw=pw, rem=rem, dele=dele)
