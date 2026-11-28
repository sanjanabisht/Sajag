from datetime import timedelta

from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from . import choices as C
from . import db
from .forms import PROFILE_FIELDS, ProfileForm
from .models import StudentProfile

bp = Blueprint("profile", __name__)

STALE_AFTER = timedelta(days=120)  # about one semester


def semester_check_due(profile, now):
    """True when a student with semesters hasn't touched their profile for a while."""
    return (profile.course in C.MAX_SEMESTER and profile.semester is not None
            and now - profile.updated_at > STALE_AFTER)


def _clean(name, value):
    if isinstance(value, str):
        return value.strip() or None  # store empty text as NULL
    return value


@bp.route("/profile", methods=["GET", "POST"])
@login_required
def edit():
    profile = current_user.profile
    is_new = profile is None
    # On GET the form is filled from the saved profile; on POST the submitted data wins.
    form = ProfileForm(obj=profile)

    if form.validate_on_submit():
        if is_new:
            profile = StudentProfile(user_id=current_user.id)
            db.session.add(profile)
        for name in PROFILE_FIELDS:
            setattr(profile, name, _clean(name, getattr(form, name).data))

        if profile.course == "Ph.D.":
            profile.semester = None

        db.session.commit()
        flash("Profile saved." if not is_new else
              "Profile saved. You're all set; relevant notices will show up for you.",
              "success")
        return redirect(url_for("main.index"))

    return render_template("profile/form.html", form=form, is_new=is_new)


@bp.route("/profile/semester", methods=["POST"])
@login_required
def confirm_semester():
    """One-click answer to the "still in semester N?" banner."""
    from .utils import now_utc

    profile = current_user.profile
    if profile is None or profile.semester is None:
        return redirect(url_for("profile.edit"))
    if request.form.get("action") == "next":
        limit = C.MAX_SEMESTER.get(profile.course, profile.semester)
        if profile.semester < limit:
            profile.semester += 1
            flash(f"Moved to semester {profile.semester}. Your notices are updated.", "success")
        else:
            flash(f"{profile.course} has {limit} semesters. Edit your profile if something "
                  "changed (for example, you finished the course).", "info")
    else:
        flash("Thanks, your semester is confirmed.", "success")
    profile.updated_at = now_utc()  # restarts the reminder clock even if nothing changed
    db.session.commit()
    return redirect(url_for("main.index"))
