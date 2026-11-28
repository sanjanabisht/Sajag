
from datetime import date, timedelta

from app import db
from app.matching import NOT_MATCHED, POSSIBLE, RELEVANT, relevance
from app.models import Notification, StudentProfile, StudentTask
from pipeline.extract import find_dates, find_deadline, find_semesters, rule_extract
from pipeline.mailer import send_pending
from pipeline.notify import queue_deadline_reminders, queue_new_notice_alerts
from pipeline.process import process_notice, process_pending

from helpers import make_notice, signup

REAPPEAR = ("MCA 2nd and 4th semester students of J.C. Bose UST are informed to submit the "
            "re-appear examination form on or before 10.11.2026 along with fee receipt and marksheet.")


# ---------------------------------------------------------------- extraction
def test_dates_are_read_day_first():
    assert [d for d, _ in find_dates("on 05/11/2026 and 5th Nov, 2026 and 31.02.2026")] == [
        date(2026, 11, 5), date(2026, 11, 5)]  # 31 Feb is not a date


def test_deadline_needs_a_deadline_phrase():
    assert find_deadline("Meeting held on 10.11.2026.") == (None, None, None)
    d, note, evidence = find_deadline("Submit on or before 10.11.2026. Last date with fine 14.11.2026.")
    assert d is None and "Several" in note and evidence is None
    d, note, evidence = find_deadline("Submit on or before 10.11.2026.")
    assert d == date(2026, 11, 10) and note is None and "10.11.2026" in evidence


def test_semesters_and_courses():
    assert find_semesters("1st, 3rd and 5th semester") == [1, 3, 5]
    r = rule_extract(REAPPEAR, "Reappear form")
    assert {(a["course"], a["semester"]) for a in r["applicability"]} == {("MCA", 2), ("MCA", 4)}
    assert r["deadline"] == date(2026, 11, 10) and r["category"] == "examination"
    assert set(r["required_documents"]) == {"Marksheet", "Fee receipt"}


def test_unclear_notice_is_flagged_not_guessed():
    r = rule_extract("Students must submit the form before the due date.", "Form")
    assert r["deadline"] is None and r["needs_verification"] and r["applicability"] == []


# ----------------------------------------------------------------- processing
def test_process_notice_fills_tables_and_is_repeatable(app):
    n = make_notice("Reappear", REAPPEAR)
    assert n.processing_status == "done" and len(n.applicability) == 2
    process_notice(n, text=REAPPEAR, use_llm=False)
    db.session.commit()
    assert len(n.applicability) == 2  # replaced, not doubled


def test_scan_without_text_is_skipped_with_note(app):
    n = make_notice("Scan", "")
    assert n.processing_status == "skipped" and n.needs_verification


def test_vendor_notice_skipped_and_failure_recorded(app):
    v = make_notice("RFQ", None, audience="vendor")
    process_notice(v)
    assert v.processing_status == "skipped"
    bad = make_notice("Broken", None, url="http://127.0.0.1:9/x.pdf")
    list(process_pending("a@b.c", session=_FailingSession()))
    db.session.refresh(bad)
    assert bad.processing_status == "failed" and "ConnectionError" in bad.processing_error


class _FailingSession:
    def get(self, *a, **k):
        import requests
        raise requests.ConnectionError("no network")


# ------------------------------------------------------------------- matching
def test_relevance_states(client):
    user = signup(client)  # MCA sem 2, hostel, has backlogs, Female
    p = user.profile
    match = make_notice("Reappear", REAPPEAR)
    other = make_notice("BTech", "B.Tech 5th semester students submit the form on or before 10.11.2026.")
    unread = make_notice("Unread", None)
    # MCA sem 2 matches, and the notice's mandatory "has backlogs" condition is satisfied
    assert relevance(match, p) == RELEVANT
    assert relevance(other, p) == NOT_MATCHED
    assert relevance(unread, p) == POSSIBLE
    p.has_backlogs = False
    assert relevance(match, p) == NOT_MATCHED


def test_girls_hostel_notice_not_for_male_student(client):
    user = signup(client, gender="Male")
    n = make_notice("Hostel", "MCA 2nd semester girls students apply for hostel on or before 10.11.2026.")
    assert relevance(n, user.profile) == NOT_MATCHED


def test_unknown_category_means_possible_not_relevant(client):
    user = signup(client, category="")
    n = make_notice("Schol", "Scholarship for MCA 2nd semester OBC students. Apply on or before 10.11.2026.")
    assert relevance(n, user.profile) == POSSIBLE


# ------------------------------------------------------------------ reminders
def test_deadline_reminders_once_per_day_and_respect_email_opt_out(client):
    user = signup(client)
    today = date(2026, 11, 9)
    db.session.add_all([
        StudentTask(user_id=user.id, title="Pay fee", due_date=today + timedelta(days=1)),
        StudentTask(user_id=user.id, title="Far away", due_date=today + timedelta(days=9)),
        StudentTask(user_id=user.id, title="Done", due_date=today + timedelta(days=1), status="done"),
    ])
    db.session.commit()
    assert queue_deadline_reminders(today) == 2          # in_app + email
    assert queue_deadline_reminders(today) == 0          # running again adds nothing
    assert queue_deadline_reminders(today + timedelta(days=1)) == 2  # the "today" reminder
    user.profile.email_reminders = False
    db.session.add(StudentTask(user_id=user.id, title="No mail", due_date=today + timedelta(days=3)))
    db.session.commit()
    assert queue_deadline_reminders(today) == 1          # in_app only
    assert Notification.query.filter_by(channel="email").count() == 2


def test_new_notice_alert_only_when_clearly_relevant(client):
    user = signup(client)
    make_notice("Reappear", REAPPEAR, published=date(2026, 11, 8))
    make_notice("Other", "B.Tech 5th semester students submit on or before 10.11.2026.",
                published=date(2026, 11, 8))
    assert queue_new_notice_alerts(today=date(2026, 11, 9)) == 2   # in_app + email, only for MCA notice
    assert queue_new_notice_alerts(today=date(2026, 11, 9)) == 0


def test_email_sending_marks_sent_and_failed(client):
    user = signup(client)
    db.session.add_all([
        Notification(user_id=user.id, kind="x", dedupe_key="a:email", title="T1", message="m",
                     channel="email"),
        Notification(user_id=user.id, kind="x", dedupe_key="b:email", title="T2", message="m",
                     channel="email")])
    db.session.commit()

    class Server:
        sent = []
        def send_message(self, msg):
            if msg["Subject"] == "T2":
                raise RuntimeError("rejected")
            Server.sent.append(msg["To"])
        def quit(self): pass

    assert send_pending(smtp_factory=Server) == (1, 1)
    assert Server.sent == ["asha@example.com"]
    assert sorted(n.delivery_status for n in Notification.query) == ["failed", "sent"]
    assert send_pending() == (0, 0)  # no SMTP settings, nothing is sent


# ------------------------------------------- alerts on "verify" notices and automatic deadlines
def _flag(n):
    n.needs_verification = True
    db.session.commit()


def test_clean_relevant_notice_alerts_and_adds_deadline_once(client):
    from pipeline.notify import queue_new_notice_alerts_and_tasks
    user = signup(client)
    n = make_notice("Reappear", REAPPEAR, published=date(2026, 11, 8))
    assert queue_new_notice_alerts_and_tasks(today=date(2026, 11, 9)) == (2, 1)
    task = StudentTask.query.filter_by(user_id=user.id, notice_id=n.id).one()
    assert task.due_date == date(2026, 11, 10)
    db.session.delete(task); db.session.commit()            # the student removes it
    assert queue_new_notice_alerts_and_tasks(today=date(2026, 11, 9)) == (0, 0)   # not added back


def test_flagged_notice_with_a_quoted_deadline_alerts_with_caution_and_adds_the_deadline(client):
    from app import db
    from pipeline.notify import queue_new_notice_alerts_and_tasks
    user = signup(client)
    n = make_notice("Reappear", REAPPEAR, published=date(2026, 11, 8))
    _flag(n)
    assert n.deadline_evidence                        # the date was read from a quoted line
    assert queue_new_notice_alerts_and_tasks(today=date(2026, 11, 9)) == (2, 1)
    msg = Notification.query.filter_by(user_id=user.id, channel="in_app").one().message
    assert "check the original notice" in msg
    assert StudentTask.query.count() == 1


def test_a_deadline_without_a_quoted_line_is_not_added_automatically(client):
    from app import db
    from pipeline.notify import queue_new_notice_alerts_and_tasks
    signup(client)
    n = make_notice("Reappear", REAPPEAR, published=date(2026, 11, 8))
    _flag(n)
    n.deadline_evidence = None
    db.session.commit()
    queue_new_notice_alerts_and_tasks(today=date(2026, 11, 9))
    assert StudentTask.query.count() == 0


def test_notice_with_unknown_audience_never_alerts(client):
    signup(client)
    n = make_notice("List", "Struck off list " + " ".join(f"2400100{2000 + i}0" for i in range(12)),
                    published=date(2026, 11, 8))
    assert n.applicability == []
    assert queue_new_notice_alerts(today=date(2026, 11, 9)) == 0


# --------------------------------------------- a Master's student must not see Bachelor's notices
def test_unknown_audience_notice_hidden_when_title_names_other_course(client):
    user = signup(client)                                   # MCA student
    unread = make_notice("B.Tech 5th semester datesheet", None)          # not read yet
    assert relevance(unread, user.profile) == NOT_MATCHED
    nobody = make_notice("Notice for UG students regarding library", "Library timing changed.")
    assert nobody.applicability == [] and relevance(nobody, user.profile) == NOT_MATCHED
    mixed = make_notice("B.Tech / MCA project viva", "Project viva schedule.")
    assert relevance(mixed, user.profile) in (POSSIBLE, RELEVANT)   # MCA is named, so keep it
    unknown = make_notice("Holiday on account of Diwali", "Institute remains closed.")
    assert relevance(unknown, user.profile) == POSSIBLE      # nothing course-specific: still shown


# ------------------------------------ batch notices and partner/vendor calls are not shown as relevant
def test_notice_for_new_admissions_is_not_relevant_to_an_older_batch(client):
    from app.matching import student_admission_year
    user = signup(client)
    p = user.profile
    p.admission_year = 2025                    # joined last year
    db.session.commit()
    first_years = make_notice("Verification of Student Particulars for Students Admitted to UTDs "
                              "in the Academic Year 2026-27", None)
    assert relevance(first_years, p) == NOT_MATCHED
    own_batch = make_notice("Fee notice for students admitted in AY 2025-26", None)
    assert relevance(own_batch, p) == POSSIBLE
    p.admission_year = 2026                    # a new admit
    db.session.commit()
    assert relevance(first_years, p) == POSSIBLE
    # with no saved year it is worked out from the semester (semester 3 in Nov 2026 = joined 2025)
    p.admission_year, p.semester = None, 3
    assert student_admission_year(p, date(2026, 11, 13)) == 2025
    p.semester = 1
    assert student_admission_year(p, date(2026, 11, 13)) == 2026


def test_empanelment_call_is_a_vendor_notice_even_if_stored_as_student(client):
    user = signup(client)
    n = make_notice("EXPRESSION OF INTEREST (EOI) for Empanelment of Knowledge & Solution Partners", None)
    n.audience = "student"
    assert relevance(n, user.profile) == NOT_MATCHED


def test_why_command_explains_a_match(client):
    user = signup(client)
    n = make_notice("Verification for Students Admitted in the Academic Year 2026-27", None)
    user.profile.admission_year = 2025
    db.session.commit()
    from flask import current_app
    out = current_app.test_cli_runner().invoke(args=["why", user.email, str(n.id)]).output
    assert "RESULT: not_matched" in out and "another batch: True" in out


def test_affiliated_college_notice_hidden_from_utd_student_and_the_reverse(client):
    user = signup(client)
    user.profile.institution_type = "utd"
    db.session.commit()
    aff = make_notice("Verification of Particulars in respect of students admitted in Affiliated "
                      "Institutes/Colleges of the University in the Academic Year 2026-27", None)
    assert relevance(aff, user.profile) == NOT_MATCHED
    utd = make_notice("Schedule for students of UTDs", None)
    assert relevance(utd, user.profile) == POSSIBLE
    user.profile.institution_type = "affiliated"
    assert relevance(utd, user.profile) == NOT_MATCHED


def test_installation_notice_is_vendor_by_title_even_if_stored_as_student(client):
    user = signup(client)
    n = make_notice("Installation of Drinking water cooler in the University.", None)
    assert relevance(n, user.profile) == NOT_MATCHED
    
    
    
    
    
    
    
    
    
    
