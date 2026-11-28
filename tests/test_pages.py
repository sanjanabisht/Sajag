

from datetime import date, timedelta

from app import db
from app.models import (ChatMessage, Notification, StudentProfile, StudentTask, User,
                        UserNoticeStatus)
from helpers import make_notice, signup

FUTURE = (date.today() + timedelta(days=5)).strftime("%d.%m.%Y")
REAPPEAR = (f"MCA 2nd semester students are informed to submit the re-appear examination form "
            f"on or before {FUTURE} along with fee receipt and marksheet.")
SCHOL = "Scholarship for B.Tech 3rd semester students. Apply on or before 10.11.2030."


def test_landing_for_visitors_dashboard_for_students(client):
    page = client.get("/")
    assert b"Never miss an" in page.data and b"How it works" in page.data
    assert client.get("/notices").status_code == 302           # needs login
    signup(client)
    dash = client.get("/")
    assert b"Welcome back, Asha" in dash.data and b"Relevant notices" in dash.data


def test_pages_require_a_profile(client):
    client.post("/register", data={"email": "n@example.com", "password": "correct-horse-9",
                                   "confirm": "correct-horse-9", "consent": "y"})
    for url in ("/notices", "/tasks", "/saved", "/chat", "/settings", "/notifications"):
        r = client.get(url)
        assert r.status_code == 302 and r.headers["Location"].endswith("/profile"), url


def test_dashboard_notices_and_filters(client):
    signup(client)
    make_notice("Reappear form", REAPPEAR)
    make_notice("BTech scholarship", SCHOL)
    make_notice("Vendor RFQ", None, audience="vendor")
    dash = client.get("/").data
    assert b"Reappear form" in dash and b"Relevant" in dash and b"Vendor RFQ" not in dash

    allp = client.get("/notices?mine=0").data
    assert b"Reappear form" in allp and b"BTech scholarship" in allp
    mine = client.get("/notices?mine=1").data
    assert b"Reappear form" in mine and b"BTech scholarship" not in mine
    assert b"BTech scholarship" in client.get("/notices?mine=0&category=scholarship").data
    assert b"Reappear form" not in client.get("/notices?mine=0&category=scholarship").data
    assert b"BTech scholarship" in client.get("/notices?mine=0&course=B.Tech&semester=3").data
    assert b"Reappear form" not in client.get("/notices?mine=0&course=B.Tech").data
    assert b"Reappear form" in client.get("/notices?mine=0&q=reappear").data
    assert client.get("/notices?mine=0&since=not-a-date").status_code == 200

    default = client.get("/notices").data                      # default list = only notices for this student
    assert b"Reappear form" in default and b"BTech scholarship" not in default

def test_notice_detail_save_and_task(client):
    user = signup(client)
    n = make_notice("Reappear form", REAPPEAR)
    page = client.get(f"/notices/{n.id}").data
    assert b"Fee receipt" in page and b"Open official notice" in page and b"Add to my deadlines" in page
    assert UserNoticeStatus.query.one().is_read is True

    client.post(f"/notices/{n.id}/save")
    assert b"Reappear form" in client.get("/saved").data
    client.post(f"/notices/{n.id}/save", data={"back": "/saved"})
    assert b"Nothing saved yet" in client.get("/saved").data

    client.post(f"/notices/{n.id}/task")
    client.post(f"/notices/{n.id}/task")                       # second click: no duplicate
    t = StudentTask.query.one()
    assert t.notice_id == n.id and t.due_date == date.today() + timedelta(days=5)
    assert b"In your deadlines" in client.get(f"/notices/{n.id}").data
    assert client.get("/notices/9999").status_code == 404


def test_save_redirect_stays_on_site(client):
    signup(client)
    n = make_notice("X", REAPPEAR)
    r = client.post(f"/notices/{n.id}/save", data={"back": "https://evil.example"})
    assert "evil" not in r.headers["Location"]


def test_notice_without_deadline_says_so(client):
    signup(client)
    n = make_notice("Vague", "MCA 2nd semester students submit the form before the due date.")
    page = client.get(f"/notices/{n.id}").data
    assert b"Deadline not clearly identified" in page and b"Double-check before you act" in page


def test_task_crud_and_isolation(client):
    signup(client)
    client.post("/tasks", data={"title": "Buy book", "due_date": "2030-01-05"})
    t = StudentTask.query.one()
    assert b"Buy book" in client.get("/tasks").data
    client.post(f"/tasks/{t.id}/toggle")
    assert StudentTask.query.one().status == "done"
    assert client.post("/tasks", data={"title": ""}).status_code == 200   # validation error

    client.post("/logout")
    signup(client, email="other@example.com")
    assert client.post(f"/tasks/{t.id}/toggle").status_code == 404
    assert client.post(f"/tasks/{t.id}/delete").status_code == 404
    assert StudentTask.query.count() == 1
    client.post("/logout")
    client.post("/login", data={"email": "asha@example.com", "password": "correct-horse-9"})
    client.post(f"/tasks/{t.id}/delete")
    assert StudentTask.query.count() == 0


def test_notifications_page_and_read(client):
    user = signup(client)
    client.post("/logout")
    other = signup(client, email="o@example.com")
    client.post("/logout")
    client.post("/login", data={"email": "asha@example.com", "password": "correct-horse-9"})
    db.session.add_all([
        Notification(user_id=user.id, kind="k", dedupe_key="a:in_app", title="Mine", message="m",
                     channel="in_app"),
        Notification(user_id=other.id, kind="k", dedupe_key="b:in_app", title="Theirs", message="m",
                     channel="in_app")])
    db.session.commit()
    page = client.get("/notifications").data
    assert b"Mine" in page and b"Theirs" not in page
    theirs = Notification.query.filter_by(user_id=other.id).one()
    client.post(f"/notifications/{theirs.id}/read")
    assert Notification.query.get(theirs.id).is_read is False   # can't touch others'
    client.post("/notifications/read")
    assert Notification.query.filter_by(user_id=user.id).one().is_read is True


def test_settings_password_reminders_delete(client):
    user = signup(client)
    r = client.post("/settings", data={"pw-current": "wrong", "pw-new": "new-password-1",
                                       "pw-confirm": "new-password-1", "pw-submit": "1"})
    assert b"Wrong password" in r.data
    client.post("/settings", data={"pw-current": "correct-horse-9", "pw-new": "new-password-1",
                                   "pw-confirm": "new-password-1", "pw-submit": "1"})
    assert User.query.one().check_password("new-password-1")

    client.post("/settings", data={"rem-submit": "1"})          # box unticked
    assert StudentProfile.query.one().email_reminders is False

    assert b"Wrong password" in client.post(
        "/settings", data={"del-password": "nope", "del-submit": "1"}).data
    client.post("/settings", data={"del-password": "new-password-1", "del-submit": "1"})
    assert User.query.count() == 0 and StudentProfile.query.count() == 0


def test_chat_answers_from_notices_with_sources(client):
    signup(client)
    n = make_notice("Reappear form", REAPPEAR)
    make_notice("BTech scholarship", SCHOL)
    client.post("/chat", data={"question": "What documents are required for the reappear form?"})
    page = client.get("/chat").data
    assert b"Fee receipt" in page and b"Marksheet" in page
    assert b"Sources:" in page and n.url.encode() in page
    assert b"BTech scholarship" not in page
    assert ChatMessage.query.count() == 2

    client.post("/chat", data={"question": "zebra giraffe"})
    assert b"could not find" in client.get("/chat").data


def test_chat_focus_on_one_notice_and_ownership(client):
    signup(client)
    n = make_notice("Reappear form", REAPPEAR)
    assert b"Explain this notice" in client.get(f"/chat?notice={n.id}").data
    client.post("/chat", data={"question": "Explain this", "focus": str(n.id)})
    assert n.url.encode() in client.get("/chat").data
    client.post("/chat/new")
    assert b"Try:" in client.get("/chat").data                  # new empty conversation


def test_profile_changes_change_notices_immediately(client):
    signup(client)                      # MCA semester 2
    n = make_notice("Sem 3 form", "MCA 3rd semester students submit the form on or before 10.11.2030.")
    assert b"Not matched" in client.get("/notices?mine=0").data
    from helpers import PROFILE
    client.post("/profile", data={**PROFILE, "semester": "3"})   # student moves to semester 3
    assert b"Relevant" in client.get("/notices").data
    assert b"Sem 3 form" in client.get("/notices?mine=1").data


def test_semester_banner_and_one_click_update(client):
    from datetime import timedelta
    user = signup(client)
    assert b"Still in semester" not in client.get("/").data            # profile is fresh
    user.profile.updated_at = now_old = user.profile.updated_at - timedelta(days=200)
    db.session.commit()
    assert b"Still in semester 2?" in client.get("/").data

    client.post("/profile/semester", data={"action": "keep"})
    assert StudentProfile.query.one().semester == 2
    assert b"Still in semester" not in client.get("/").data            # clock restarted

    StudentProfile.query.one().updated_at -= timedelta(days=200)
    db.session.commit()
    client.post("/profile/semester", data={"action": "next"})
    assert StudentProfile.query.one().semester == 3


def test_semester_next_stops_at_course_limit(client):
    from helpers import PROFILE
    signup(client, semester="4")                                       # MCA has 4
    client.post("/profile/semester", data={"action": "next"})
    assert StudentProfile.query.one().semester == 4


def test_notice_page_shows_full_date_schedule(client):
    from app import db
    from helpers import make_notice, signup
    signup(client)
    n = make_notice("Reappear", "MCA 2nd semester students submit on or before 10.11.2026.")
    n.structured_facts = {"deadlines": [
        {"date": "2026-11-14", "kind": "fee_stage_date", "fee_inr": 500, "source_quote": "after 14.11.2026"},
        {"date": "2026-11-10", "kind": "last_date", "source_quote": "on or before 10.11.2026"}]}
    db.session.commit()
    html = client.get(f"/notices/{n.id}").get_data(as_text=True)
    assert "All dates in this notice" in html and html.index("2026-11-10") < html.index("2026-11-14")


# ------------------------------------------------ 30-day window on lists, full history for the chatbot
def test_old_notices_leave_the_lists_but_stay_reachable(client):
    from datetime import date, timedelta
    from app.chatbot import answer
    from helpers import make_notice, signup
    user = signup(client)
    old = make_notice("Old reappear form", "MCA 2nd semester students submit reappear form on or before "
                      "10.01.2026.", published=date.today() - timedelta(days=90))
    new = make_notice("New reappear form", "MCA 2nd semester students submit reappear form on or before "
                      "10.12.2099.", published=date.today() - timedelta(days=3))
    page = client.get("/notices").data
    assert b"New reappear form" in page and b"Old reappear form" not in page          # hidden from the list
    assert b"Old reappear form" in client.get("/notices?older=1").data                # opt-in
    assert client.get(f"/notices/{old.id}").status_code == 200                       # direct link still works
    assert b"Old reappear form" not in client.get("/").data                          # dashboard too
    text, sources = answer("what was the old reappear form notice", user.profile)
    assert old in sources                                                            # the chatbot still finds it


def test_dashboard_count_is_confirmed_relevant_only_but_possible_ones_are_listed(client):
    from datetime import date, timedelta
    from app import db
    from helpers import make_notice, signup
    signup(client)
    n = make_notice("Reappear form", "MCA 2nd semester students submit on or before 10.12.2099.",
                    published=date.today() - timedelta(days=2))
    html = client.get("/").data.decode()
    assert '<b>1</b><span>Relevant notices' in html                   # confirmed
    n.needs_verification = True                                      # now only "possibly relevant"
    db.session.commit()
    html = client.get("/").data.decode()
    assert '<b>1</b><span>Relevant notices' in html and "Reappear form" in html   # still counted: audience matches


def test_course_filter_also_finds_notices_for_all_courses(client):
    from app import db
    from app.models import NoticeApplicability
    from helpers import make_notice, signup
    signup(client)
    n = make_notice("Practical exams for all UG and PG courses", None)
    n.processing_status = "done"
    n.applicability[:] = [NoticeApplicability(course=None, semester=3)]
    db.session.commit()
    assert b"Practical exams" in client.get("/notices?mine=0&course=MCA&semester=3").data
    assert b"Practical exams" not in client.get("/notices?mine=0&course=MCA&semester=4").data



def test_latest_updates_on_dashboard_hide_notices_that_do_not_match(client):
    from datetime import date, timedelta
    from helpers import make_notice, signup
    signup(client)
    make_notice("Date-sheet for B.Tech 5th semester", "B.Tech 5th semester students.",
                published=date.today() - timedelta(days=1))
    html = client.get("/").data.decode()
    assert "B.Tech 5th semester" not in html


def test_dashboard_puts_a_confirmed_deadline_on_my_deadlines_without_waiting(client):
    from datetime import date, timedelta
    from app import db
    from app.models import StudentTask
    from helpers import make_notice, signup
    user = signup(client)
    soon = date.today() + timedelta(days=3)
    n = make_notice("Reappear form MCA 2nd semester",
                    f"MCA 2nd semester students submit the form on or before {soon:%d.%m.%Y}.",
                    published=date.today() - timedelta(days=10))
    assert n.deadline == soon and n.deadline_evidence
    html = client.get("/").data.decode()
    task = StudentTask.query.filter_by(user_id=user.id, notice_id=n.id).one()
    assert task.due_date == soon and '<b>1</b><span>Deadlines' in html
    db.session.delete(task); db.session.commit()
    client.get("/")
    assert StudentTask.query.filter_by(user_id=user.id, notice_id=n.id).count() == 0   # stays deleted


def test_dashboard_lists_every_relevant_notice_the_count_promises(client):
    from datetime import date, timedelta
    from helpers import make_notice, signup
    signup(client)
    for i in range(10):
        make_notice(f"Reappear form MCA 2nd semester batch {i}", "MCA 2nd semester students submit the form.",
                    published=date.today() - timedelta(days=i))
    html = client.get("/").data.decode()
    assert "<b>10</b><span>Relevant notices" in html
    assert all(f"batch {i}" in html for i in range(10))     # none of the counted notices is cut off


def test_marking_a_deadline_done_removes_the_notice_from_dashboard_and_count(client):
    from datetime import date, timedelta
    from app import db
    from app.models import StudentTask
    from helpers import make_notice, signup
    user = signup(client)
    soon = date.today() + timedelta(days=3)
    n = make_notice("Reappear form MCA 2nd semester",
                    f"MCA 2nd semester students submit the form on or before {soon:%d.%m.%Y}.",
                    published=date.today() - timedelta(days=2))
    html = client.get("/").data.decode()
    assert "Reappear form" in html and "<b>1</b><span>Relevant notices" in html
    task = StudentTask.query.filter_by(user_id=user.id, notice_id=n.id).one()
    task.status = "done"; db.session.commit()
    html = client.get("/").data.decode()
    assert "Reappear form" not in html and "<b>0</b><span>Relevant notices" in html
    assert StudentTask.query.filter_by(user_id=user.id, notice_id=n.id).count() == 1   # not re-added
    task.status = "pending"; db.session.commit()
    assert "Reappear form" in client.get("/").data.decode()                             # undo brings it back


def test_dashboard_counts_every_upcoming_deadline_not_only_the_next_14_days(client):
    import re
    from datetime import date, timedelta
    from app import db
    from app.models import StudentTask
    from helpers import signup
    user = signup(client)
    for days in (3, 40, 200):
        db.session.add(StudentTask(user_id=user.id, title=f"task {days}", due_date=date.today() + timedelta(days=days)))
    db.session.add(StudentTask(user_id=user.id, title="old", due_date=date.today() - timedelta(days=2)))
    db.session.commit()
    html = client.get("/").data.decode()
    assert re.search(r"<b>4</b><span>[^<]*[Dd]eadlines", html)      # three ahead + one overdue
    assert "task 3" in html and "old" in html                       # nearest day and the overdue one are shown
    assert "task 200" in client.get("/tasks").data.decode()         # the far one is on My Deadlines


def test_due_soon_shows_only_the_nearest_day_but_the_count_and_page_list_all(client):
    import re
    from datetime import date, timedelta
    from app import db
    from app.models import StudentTask
    from helpers import signup
    user = signup(client)
    near, far = date.today() + timedelta(days=5), date.today() + timedelta(days=60)
    for title, d in (("first form", near), ("second form", near), ("later form", far)):
        db.session.add(StudentTask(user_id=user.id, title=title, due_date=d))
    db.session.commit()
    html = client.get("/").data.decode()
    assert "first form" in html and "second form" in html          # both on the nearest day
    assert "later form" not in html                                 # a later day is not "due soon"
    assert re.search(r"<b>3</b><span>[^<]*[Dd]eadlines", html)      # the card counts all three
    assert "later form" in client.get("/tasks").data.decode()       # clicking it shows every deadline


def test_deadlines_card_counts_upcoming_and_overdue_together(client):
    import re
    from datetime import date, timedelta
    from app import db
    from app.models import StudentTask
    from helpers import signup
    user = signup(client)
    db.session.add(StudentTask(user_id=user.id, title="ahead", due_date=date.today() + timedelta(days=9)))
    db.session.add(StudentTask(user_id=user.id, title="missed", due_date=date.today() - timedelta(days=2)))
    db.session.commit()
    html = client.get("/").data.decode()
    assert re.search(r'href="/tasks"[^>]*>\s*<b>2</b><span>Deadlines', html)      # both, opens My Deadlines
    assert "Pending tasks" not in html


def test_notice_page_shows_one_short_double_check_note_with_details_tucked_away(client):
    from app import db
    from helpers import make_notice, signup
    signup(client)
    n = make_notice("Reappear form MCA 2nd semester", "MCA 2nd semester students submit the form.")
    n.needs_verification, n.extraction_method = True, "ocr"
    n.verification_notes = "30 facts were read from the page image; Read from a scanned page"
    db.session.commit()
    html = client.get(f"/notices/{n.id}").data.decode()
    assert "Double-check before you act" in html and "scanned copy" in html
    assert "Verify this one" not in html and html.count('class="why"') == 1     # one note, not two
    assert "What was unclear?" in html and "30 facts were read" in html          # raw notes only inside the fold