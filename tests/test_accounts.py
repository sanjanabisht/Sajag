"""Register / login / profile flow. Runs on an in-memory DB with CSRF switched off."""
from app import db
from app.models import StudentProfile, User

REGISTER = {"email": "Asha@Example.com", "password": "correct-horse-9",
            "confirm": "correct-horse-9", "consent": "y"}

PROFILE = {
    "full_name": "Asha Sharma", "gender": "Female", "category": "OBC",
    "family_income_band": "2.5 to 5 lakh",
    "institution_type": "utd", "course": "MCA", "department": "Computer Science and Applications",
    "semester": "3", "admission_year": "2025", "residence": "hostel",
    "has_backlogs": "y", "email_reminders": "y",
}


def register(client, **overrides):
    return client.post("/register", data={**REGISTER, **overrides})


def login(client, email="asha@example.com", password="correct-horse-9", **extra):
    return client.post("/login", data={"email": email, "password": password, **extra})


# ---------------------------------------------------------------- register
def test_register_creates_user_and_goes_to_profile(client, app):
    r = register(client)
    assert r.status_code == 302 and r.headers["Location"].endswith("/profile")
    user = User.query.one()
    assert user.email == "asha@example.com"            # lower-cased
    assert user.password_hash != REGISTER["password"]  # hashed, never plain text
    assert user.check_password("correct-horse-9") and not user.check_password("nope")
    # the new user is logged in and sees the "complete your profile" step
    page = client.get("/profile")
    assert b"Complete your profile" in page.data


def test_register_rejects_bad_input(client):
    cases = [
        ({"password": "short", "confirm": "short"}, b"at least 8 characters"),
        ({"confirm": "different-pass-1"}, b"Passwords do not match"),
        ({"consent": ""}, b"agree to continue"),
        ({"email": "not-an-email"}, b"email"),
    ]
    for overrides, expected in cases:
        r = register(client, **overrides)
        assert r.status_code == 200 and expected.lower() in r.data.lower(), overrides
    assert User.query.count() == 0


def test_register_duplicate_email(client):
    register(client)
    client.post("/logout")
    r = register(client, email="ASHA@example.com")
    assert r.status_code == 200 and b"already registered" in r.data
    assert User.query.count() == 1


# ------------------------------------------------------------------- login
def test_login_flow_and_generic_error(client):
    register(client)
    client.post("/logout")

    bad = login(client, password="wrong-password")
    assert b"Invalid email or password" in bad.data
    unknown = login(client, email="nobody@example.com")
    assert b"Invalid email or password" in unknown.data

    ok = login(client)
    assert ok.status_code == 302 and ok.headers["Location"].endswith("/profile")  # no profile yet


def test_login_does_not_follow_external_next(client):
    register(client)
    client.post("/logout")
    for evil in ("https://evil.example/steal", "//evil.example", "/\\evil.example"):
        r = client.post("/login?next=" + evil,
                        data={"email": "asha@example.com", "password": "correct-horse-9"})
        assert r.status_code == 302 and "evil.example" not in r.headers["Location"], evil
        client.post("/logout")


def test_login_follows_local_next(client):
    register(client)
    client.post("/logout")
    r = client.post("/login?next=/?audience=all",
                    data={"email": "asha@example.com", "password": "correct-horse-9"})
    assert r.headers["Location"] == "/?audience=all"


def test_profile_requires_login(client):
    r = client.get("/profile")
    assert r.status_code == 302 and "/login?next=" in r.headers["Location"]


def test_logout_requires_post(client):
    register(client)
    assert client.get("/logout").status_code == 405
    assert client.post("/logout").status_code == 302
    assert client.get("/profile").status_code == 302  # logged out again


# ----------------------------------------------------------------- profile
def test_profile_saved_to_database(client):
    register(client)
    r = client.post("/profile", data=PROFILE)
    assert r.status_code == 302 and r.headers["Location"] == "/"
    p = StudentProfile.query.one()
    assert (p.full_name, p.gender) == ("Asha Sharma", "Female")
    assert (p.institution_type, p.course, p.semester, p.admission_year) == ("utd", "MCA", 3, 2025)
    assert p.department == "Computer Science and Applications" and p.residence == "hostel"
    assert p.category == "OBC" and p.family_income_band == "2.5 to 5 lakh"
    assert p.has_backlogs is True and p.email_reminders is True
    assert p.user.email == "asha@example.com"


def test_profile_can_be_edited_and_is_prefilled(client):
    register(client)
    client.post("/profile", data=PROFILE)
    page = client.get("/profile")
    assert b"Asha Sharma" in page.data and b"My profile" in page.data

    client.post("/profile", data={**PROFILE, "semester": "4", "has_backlogs": ""})
    assert StudentProfile.query.count() == 1           # updated, not duplicated
    p = StudentProfile.query.one()
    assert p.semester == 4 and p.has_backlogs is False


def test_optional_sensitive_fields_can_be_left_blank(client):
    register(client)
    data = {**PROFILE, "category": "", "family_income_band": ""}
    assert client.post("/profile", data=data).status_code == 302
    p = StudentProfile.query.one()
    assert p.category is None and p.family_income_band is None


def test_profile_validation_errors(client):
    register(client)
    cases = [
        ({"semester": "6"}, b"MCA has 4 semesters"),
        ({"semester": ""}, b"Enter your current semester"),
        ({"admission_year": "1999"}, b"between 2012"),
        ({"course": ""}, b"Select your course"),
        ({"institution_type": ""}, b"Select an option"),
        ({"full_name": "A"}, b"between 2 and 120"),
        ({"gender": "Robot"}, b"Not a valid choice"),
    ]
    for overrides, expected in cases:
        r = client.post("/profile", data={**PROFILE, **overrides})
        assert r.status_code == 200 and expected.lower() in r.data.lower(), overrides
    assert StudentProfile.query.count() == 0


def test_phd_needs_no_semester(client):
    register(client)
    data = {**PROFILE, "course": "Ph.D.", "semester": "", "department": "Chemistry"}
    assert client.post("/profile", data=data).status_code == 302
    assert StudentProfile.query.one().semester is None


def test_removed_fields_are_ignored_not_stored(client):
    """Old clients may still post fields we no longer collect; they must be dropped."""
    register(client)
    data = {**PROFILE, "date_of_birth": "2001-05-17", "phone": "9876543210",
            "roll_number": "25-MCA-017", "is_pwd": "y", "interests": ["Sports"]}
    assert client.post("/profile", data=data).status_code == 302
    p = StudentProfile.query.one()
    for gone in ("date_of_birth", "phone", "home_state", "is_pwd", "institute_name",
                 "roll_number", "university_reg_no", "backlog_count", "interests"):
        assert not hasattr(p, gone), gone


def test_registered_user_with_profile_lands_on_notices(client):
    register(client)
    client.post("/profile", data=PROFILE)
    client.post("/logout")
    r = login(client)
    assert r.headers["Location"] == "/"


def test_deleting_user_removes_profile(client, app):
    register(client)
    client.post("/profile", data=PROFILE)
    db.session.delete(User.query.one())
    db.session.commit()
    assert StudentProfile.query.count() == 0
