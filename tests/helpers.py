from datetime import date

from app import db
from app.models import Notice, StudentProfile, User, url_digest
from pipeline.process import process_notice

PROFILE = {
    "full_name": "Asha Sharma", "gender": "Female", "category": "OBC",
    "family_income_band": "2.5 to 5 lakh", "institution_type": "utd", "course": "MCA",
    "department": "Computer Science and Applications", "semester": "2", "admission_year": "2025",
    "residence": "hostel", "has_backlogs": "y", "email_reminders": "y",
}


def signup(client, email="asha@example.com", **profile):
    client.post("/register", data={"email": email, "password": "correct-horse-9",
                                   "confirm": "correct-horse-9", "consent": "y"})
    client.post("/profile", data={**PROFILE, **profile})
    return User.query.filter_by(email=email).one()


def make_notice(title, text=None, published=date(2026, 11, 1), audience="student", kind="pdf",
                url=None):
    url = url or f"https://example.org/{abs(hash(title))}.pdf"
    n = Notice(title=title, url=url, url_hash=url_digest(url), published=published,
               kind=kind, audience=audience)
    db.session.add(n)
    db.session.flush()
    if text is not None:
        process_notice(n, text=text, use_llm=False)
    db.session.commit()
    return n
