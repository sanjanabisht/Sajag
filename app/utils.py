from datetime import datetime, timezone
from functools import wraps

from flask import flash, redirect, url_for
from flask_login import current_user, login_required


def now_utc():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def profile_required(view):
    """Login needed, and the profile must be filled in (matching needs it)."""
    @wraps(view)
    @login_required
    def wrapped(*args, **kwargs):
        if current_user.profile is None:
            flash("Please complete your profile first.", "info")
            return redirect(url_for("profile.edit"))
        return view(*args, **kwargs)
    return wrapped
