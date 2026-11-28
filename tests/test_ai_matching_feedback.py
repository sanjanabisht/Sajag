
import json
from datetime import date

from app import db
from app.matching import NOT_MATCHED, POSSIBLE, RELEVANT, relevance
from app.models import Notice, NoticeApplicability, NoticeFeedback, UserNoticeStatus
from helpers import make_notice, signup


def ai_notice(title, rows, audience_type="students", verify=False):
    """A notice the AI has read: its record, not the title, decides."""
    n = make_notice(title, None)
    n.processing_status, n.needs_verification = "done", verify
    n.structured_facts = {"source": "ai", "audience_type": audience_type}
    n.applicability[:] = [NoticeApplicability(**r) for r in rows]
    db.session.commit()
    return n


def test_ai_record_decides_not_the_title(client):
    user = signup(client)
    p = user.profile
    p.institution_type, p.admission_year, p.semester = "utd", 2025, 3
    db.session.commit()
    # an unusual title no rule has ever seen; the AI says it is for affiliated colleges only
    n = ai_notice("Intimation regarding mandatory portal activity", [{"institution_type": "affiliated"}])
    assert relevance(n, p) == NOT_MATCHED
    n2 = ai_notice("Intimation regarding portal activity II", [{"institution_type": "utd", "course": "MCA"}])
    assert relevance(n2, p) == RELEVANT
    n3 = ai_notice("Closed for Diwali", [], audience_type="everyone")
    assert relevance(n3, p) == RELEVANT                         # information for all students
    n4 = ai_notice("Something unclear", [], audience_type="students")
    assert relevance(n4, p) == POSSIBLE                         # AI could not name an audience: verify


def test_title_guess_is_only_a_backup_when_the_ai_record_is_missing_details(client):
    user = signup(client)
    p = user.profile
    p.admission_year = 2025
    db.session.commit()
    # the AI gave a row without a joining year, but the title says 2026 batch: still hidden
    n = ai_notice("Particulars of students admitted in AY 2026-27", [{"course": None}])
    assert relevance(n, p) == NOT_MATCHED
    # the AI recorded the batch itself (2025): trust it
    n2 = ai_notice("Particulars of students admitted in AY 2026-27 (revised)", [{"admission_year": 2025}])
    assert relevance(n2, p) == RELEVANT


def test_not_meant_for_me_hides_the_notice_and_can_be_undone(client):
    user = signup(client)
    n = make_notice("Reappear form", "MCA 2nd semester students submit on or before 10.12.2099.")
    assert b"Reappear form" in client.get("/").data
    client.post(f"/notices/{n.id}/feedback", data={"kind": "not_for_me"})
    assert NoticeFeedback.query.filter_by(user_id=user.id, kind="not_for_me").count() == 1
    assert b"Reappear form" not in client.get("/").data
    assert b"Reappear form" not in client.get("/notices").data
    assert client.get(f"/notices/{n.id}").status_code == 200                        # still reachable
    client.post(f"/notices/{n.id}/feedback", data={"kind": "undo"})
    assert b"Reappear form" in client.get("/notices").data
    assert NoticeFeedback.query.count() == 0


def test_wrong_info_feedback_is_recorded_once_and_does_not_hide(client):
    user = signup(client)
    n = make_notice("Reappear form", "MCA 2nd semester students submit on or before 10.12.2099.")
    for _ in range(2):
        client.post(f"/notices/{n.id}/feedback", data={"kind": "wrong_info", "comment": "date is wrong"})
    assert NoticeFeedback.query.count() == 1
    assert b"Reappear form" in client.get("/notices").data
    assert client.post(f"/notices/{n.id}/feedback", data={"kind": "nonsense"}).status_code == 400


def test_evaluate_command_reports_wrong_answers(client, tmp_path):
    from flask import current_app
    make_notice("Installation of Drinking water cooler in the University.", None)
    gold = [{"title_contains": "drinking water cooler", "cases": [
        {"profile": {"course": "MCA"}, "should_show": False},
        {"profile": {"course": "MCA"}, "should_show": True, "note": "deliberately wrong answer"}]}]
    f = tmp_path / "gold.json"
    f.write_text(json.dumps(gold))
    out = current_app.test_cli_runner().invoke(args=["evaluate", str(f)]).output
    assert "1/2 correct" in out and "wrongly hidden: 1" in out and "deliberately wrong answer" in out


def test_feedback_command_lists_reports(client):
    from flask import current_app
    user = signup(client)
    n = make_notice("Reappear form", "MCA 2nd semester students submit.")
    client.post(f"/notices/{n.id}/feedback", data={"kind": "wrong_info", "comment": "date is wrong"})
    out = current_app.test_cli_runner().invoke(args=["feedback"]).output
    assert "wrong_info" in out and "Reappear form" in out and "date is wrong" in out


def test_ai_read_notice_that_matches_is_relevant_even_if_some_details_are_unconfirmed(client):
    user = signup(client)
    p = user.profile
    n = ai_notice("Conduct of Practical Examinations of all UG and PG courses",
                  [{"course": "MCA", "semester": 2}], verify=True)      # flagged for a date to check
    assert relevance(n, p) == RELEVANT
    html = client.get("/").data.decode()
    assert '<b>1</b><span>Relevant notices' in html
    assert "could not be confirmed automatically" in html
    assert "Upcoming" not in html or "Practical" in html                  # card still shown
    # the same flag on a notice read only by rules stays "possible"
    r = make_notice("Reappear form", "MCA 2nd semester students submit on or before 10.12.2099.")
    r.needs_verification = True
    db.session.commit()
    assert relevance(r, p) == RELEVANT


def test_title_for_all_ug_and_pg_wins_over_narrow_stored_rows():
    from types import SimpleNamespace as NS
    from app.matching import _title_names_student
    p = NS(semester=3)
    t = "Practical Examinations of all UG and PG 3rd- 5th and 7th Semester courses"
    assert _title_names_student(NS(title=t), p)
    assert not _title_names_student(NS(title=t), NS(semester=2))
    assert not _title_names_student(NS(title="Practical exams B.Tech 3rd semester"), p)


def test_uncheckable_condition_does_not_downgrade_a_matching_notice(client):
    from app import db
    from app.models import NoticeEligibility
    user = signup(client)
    n = ai_notice("Practical exams for MCA", [{"course": "MCA", "semester": 2}], verify=True)
    n.eligibility.append(NoticeEligibility(criterion_type="other", criterion_value=None,
                                           condition_text="Subject: Conduct of Practical", is_mandatory=True,
                                           needs_manual_verification=True))
    db.session.commit()
    assert relevance(n, user.profile) == RELEVANT


def test_title_that_excludes_the_students_semester_or_course_hides_the_notice(client):
    user = signup(client)
    p = user.profile
    p.semester = 1
    db.session.commit()
    n = ai_notice("Final Date-sheets for End-Semester Examinations for Various UG and PG courses (except 1st semester)",
                  [{"course": None, "semester": None}], verify=False)
    assert relevance(n, p) == NOT_MATCHED                   # semester 1 is left out
    p.semester = 3
    assert relevance(n, p) == RELEVANT
    m = ai_notice("Date-sheet for all PG courses excluding MCA", [{"course": None, "semester": None}], verify=False)
    assert relevance(m, p) == NOT_MATCHED