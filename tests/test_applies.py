from datetime import date, timedelta

from app import db
from app.matching import POSSIBLE, RELEVANT, relevance
from app.models import StudentTask
from helpers import make_notice, signup

ROLLS = [f"2412{n:04d}" for n in range(1, 11)]


def _possible_notice(deadline=True):
    n = make_notice("Pending documents of admitted students", "Students: " + ", ".join(ROLLS))
    n.processing_status, n.extraction_method = "done", "text"
    n.structured_facts = {"source": "ai", "audience_type": "students"}
    if deadline:
        n.deadline = date.today() + timedelta(days=6)
    db.session.commit()
    return n


def test_applies_to_me_makes_relevant_and_adds_deadline(client, app):
    user = signup(client)
    n = _possible_notice()
    assert relevance(n, user.profile) == POSSIBLE
    assert b"This applies to me" in client.get(f"/notices/{n.id}").data
    r = client.post(f"/notices/{n.id}/applies")
    assert r.status_code == 302
    db.session.expire_all()
    assert relevance(n, user.profile) == RELEVANT
    task = StudentTask.query.filter_by(user_id=user.id, notice_id=n.id).one()
    assert task.due_date == n.deadline
    page = client.get(f"/notices/{n.id}").data
    assert b"You marked this as relevant" in page and b"This applies to me" not in page


def test_applies_twice_makes_one_task_and_undo_reverts(client, app):
    user = signup(client)
    n = _possible_notice()
    client.post(f"/notices/{n.id}/applies"); client.post(f"/notices/{n.id}/applies")
    assert StudentTask.query.filter_by(notice_id=n.id).count() == 1
    client.post(f"/notices/{n.id}/applies", data={"undo": "1"})
    db.session.expire_all()
    assert relevance(n, user.profile) == POSSIBLE


def test_applies_without_a_deadline_adds_no_task(client, app):
    user = signup(client)
    n = _possible_notice(deadline=False)
    client.post(f"/notices/{n.id}/applies")
    assert StudentTask.query.filter_by(user_id=user.id).count() == 0


def test_add_from_notice_goes_back_to_dashboard_and_ignores_external_back(client, app):
    signup(client)
    n = _possible_notice()
    r = client.post(f"/notices/{n.id}/task", data={"back": "/"})
    assert r.headers["Location"].endswith("/")
    r = client.post(f"/notices/{n.id}/task", data={"back": "https://evil.example"})
    assert f"/notices/{n.id}" in r.headers["Location"]


def test_deleted_deadline_is_gone_from_the_dashboard_list(client, app):
    from app.models import Notice
    user = signup(client)
    n = make_notice("Reappear form", f"MCA 2nd semester students submit the re-appear form on or before "
                    f"{(date.today() + timedelta(days=6)).strftime('%d.%m.%Y')} with fee receipt.")
    assert b"Reappear form" in client.get("/").data
    task = StudentTask.query.filter_by(user_id=user.id, notice_id=n.id).one()   # auto-added
    client.post(f"/tasks/{task.id}/delete")
    assert StudentTask.query.filter_by(notice_id=n.id).count() == 0
    dash = client.get("/").data
    assert b"not in your deadlines yet" not in dash
    assert StudentTask.query.filter_by(notice_id=n.id).count() == 0          # and not re-added


def test_deleting_a_task_added_by_applies_to_me_keeps_it_deleted(client, app):
    user = signup(client)
    n = _possible_notice()
    client.post(f"/notices/{n.id}/applies")
    task = StudentTask.query.filter_by(user_id=user.id, notice_id=n.id).one()
    client.post(f"/tasks/{task.id}/delete")
    client.get("/")
    assert StudentTask.query.filter_by(notice_id=n.id).count() == 0
    assert b"not in your deadlines yet" not in client.get("/").data


def test_undo_removes_the_deadline_it_added(client, app):
    user = signup(client)
    n = _possible_notice()
    client.post(f"/notices/{n.id}/applies")
    assert StudentTask.query.filter_by(user_id=user.id, notice_id=n.id).count() == 1
    client.post(f"/notices/{n.id}/applies", data={"undo": "1"})
    assert StudentTask.query.filter_by(user_id=user.id, notice_id=n.id).count() == 0
    client.post(f"/notices/{n.id}/applies")                     # and it can be added again
    assert StudentTask.query.filter_by(user_id=user.id, notice_id=n.id).count() == 1