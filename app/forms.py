from datetime import date
import re

from flask_wtf import FlaskForm
from wtforms import (BooleanField, IntegerField, PasswordField, SelectField,
                     StringField, SubmitField)
from wtforms.validators import (DataRequired, Email, EqualTo, InputRequired, Length,
                                NumberRange, Optional, Regexp, ValidationError)

from . import choices as C
from .models import User


def _strip(value):
    return value.strip() if isinstance(value, str) else value


def _email_filter(value):
    return value.strip().lower() if isinstance(value, str) else value


def _select(values, blank="Select"):
    choices = [("", blank)]
    for v in values:
        choices.append(v if isinstance(v, tuple) else (v, v))
    return choices


# ------------------------------------------------------------------ auth forms
class RegisterForm(FlaskForm):
    email = StringField(
        "Email", filters=[_email_filter],
        validators=[DataRequired(), Email(check_deliverability=False), Length(max=255)],
        render_kw={"autocomplete": "email"},
    )
    password = PasswordField(
        "Password",
        validators=[DataRequired(), Length(min=8, max=128, message="Use at least 8 characters.")],
        render_kw={"autocomplete": "new-password"},
        description="At least 8 characters. Don't reuse your university or email password.",
    )
    confirm = PasswordField(
        "Confirm password",
        validators=[DataRequired(), EqualTo("password", message="Passwords do not match.")],
        render_kw={"autocomplete": "new-password"},
    )
    consent = BooleanField(
        "I agree that this site stores the details I enter, to show me relevant university "
        "notices and send reminders. I can change them at any time.",
        validators=[DataRequired(message="You need to agree to continue.")],
    )
    submit = SubmitField("Create account")

    def validate_email(self, field):
        if User.query.filter_by(email=field.data).first():
            raise ValidationError("This email is already registered. Try logging in.")


class LoginForm(FlaskForm):
    email = StringField("Email", filters=[_email_filter],
                        validators=[DataRequired()], render_kw={"autocomplete": "email"})
    password = PasswordField("Password", validators=[DataRequired()],
                             render_kw={"autocomplete": "current-password"})
    remember = BooleanField("Keep me logged in on this device")
    submit = SubmitField("Log in")


# --------------------------------------------------------------- profile form
class ProfileForm(FlaskForm):
    # ---- personal
    full_name = StringField("Full name", filters=[_strip],
                            validators=[DataRequired(), Length(min=2, max=120)],
                            render_kw={"autocomplete": "name"})
    gender = SelectField("Gender", choices=_select(C.GENDERS),
                         validators=[DataRequired(message="Select an option.")],
                         description="Used for notices meant for particular students, such as "
                                     "girls' hostel allotment and scholarships for girl students.")
    category = SelectField("Category (optional)",
                           choices=_select(C.CATEGORIES, "Prefer not to say"),
                           description="Only used to find scholarships and schemes you may be "
                                       "eligible for.")
    family_income_band = SelectField(
        "Annual family income (optional)",
        choices=_select(C.INCOME_BANDS, "Prefer not to say"),
        description="Only used for income-based scholarships.")

    # ---- academic
    institution_type = SelectField("Where do you study?",
                                   choices=_select(C.INSTITUTION_TYPES),
                                   validators=[DataRequired(message="Select an option.")],
                                   description="The university sends separate notices to its own "
                                               "departments and to affiliated institutes.")
    course = SelectField("Course", choices=_select(C.COURSES),
                         validators=[DataRequired(message="Select your course.")])
    department = SelectField("Department", choices=_select(C.DEPARTMENTS),
                             validators=[DataRequired(message="Select your department.")])
    semester = IntegerField("Current semester", validators=[Optional(), NumberRange(1, 8)],
                            description="Leave empty for Ph.D.")
    admission_year = IntegerField(
        "Year of admission",
        validators=[InputRequired(message="Enter your admission year."),
                    NumberRange(2012, date.today().year,
                                message=f"Enter a year between 2012 and {date.today().year}.")],
        description="Used for batch notices such as passing-out year or convocation.")
    residence = SelectField("Residence", choices=_select(C.RESIDENCE),
                            validators=[DataRequired(message="Select an option.")],
                            description="Decides whether hostel and bus-pass notices apply to you.")
    has_backlogs = BooleanField("I have backlog / reappear papers")
    
    roll_number = StringField(
        "University roll number (optional)",
        filters=[lambda v: re.sub(r"[\s-]", "", v) if isinstance(v, str) else v],
        validators=[Optional(), Regexp(r"^\d{8,12}$", message="Enter 8 to 12 digits, for example 24123456.")],
        description="Used only to check notices that list student roll numbers, such as exam or "
                    "scholarship lists. Never shown to anyone else.")

    # ---- preferences
    email_reminders = BooleanField("Email me about deadlines and relevant notices", default=True)

    submit = SubmitField("Save profile")

    def validate(self, extra_validators=None):
        ok = super().validate(extra_validators)
        course, sem = self.course.data, self.semester.data
        if course and course in C.MAX_SEMESTER:
            if sem is None:
                self.semester.errors = list(self.semester.errors) + ["Enter your current semester."]
                ok = False
            elif sem > C.MAX_SEMESTER[course]:
                self.semester.errors = list(self.semester.errors) + [
                    f"{course} has {C.MAX_SEMESTER[course]} semesters."]
                ok = False
        return ok


# Form fields that map one-to-one to StudentProfile columns.
PROFILE_FIELDS = [
    "full_name", "gender", "category", "family_income_band", "institution_type",
    "course", "department", "semester", "admission_year", "residence", "has_backlogs",
    "email_reminders",
]
