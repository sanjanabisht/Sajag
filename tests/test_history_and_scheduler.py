from datetime import date, timedelta

from app import db
from app.models import Notice, ChatMessage, url_digest
from helpers import make_notice, signup
from pipeline import runner


def _bulk_filler(count):
    for i in range(count):
        url = f"https://example.org/filler{i}.pdf"
        db.session.add(Notice(title=f"Library timing update {i}", url=url, url_hash=url_digest(url),
                              published=date(2026, 11, 1), kind="pdf", audience="student"))
    db.session.commit()


def test_chatbot_finds_old_notices_beyond_the_newest_300(client):
    signup(client)
    old = make_notice("Date-sheet MCA 2nd semester May 2025",
                      "Date sheet for MCA 2nd semester examination. Practical on 20.05.2025.",
                      published=date(2025, 5, 2))
    _bulk_filler(350)                                   # newer notices push the old one out of any "latest 300" window
    client.post("/chat", data={"question": "Show the date sheet for May 2025"})
    page = client.get("/chat").data
    assert old.url.encode() in page and b"Date-sheet MCA 2nd semester May 2025" in page
    assert b"Library timing" not in page
    assert b"all 351 notices" in page and b"02 May 2025" in page


def test_chatbot_finds_words_that_only_appear_in_the_full_text(client):
    signup(client)
    n = make_notice("Notice regarding forms", "MCA 2nd semester students must bring a bonafide certificate.",
                    published=date(2025, 8, 1))
    client.post("/chat", data={"question": "Is a bonafide certificate needed?"})
    assert n.url.encode() in client.get("/chat").data


def test_upcoming_question_lists_notices_with_future_deadlines(client):
    signup(client)
    soon = (date.today() + timedelta(days=4)).strftime("%d.%m.%Y")
    make_notice("Reappear form", f"MCA 2nd semester students submit the form on or before {soon}.")
    make_notice("Old form", "MCA 2nd semester students submit the form on or before 10.01.2024.",
                published=date(2024, 1, 1))
    client.post("/chat", data={"question": "What are the upcoming deadlines?"})
    page = client.get("/chat").data
    assert b"Reappear form" in page
    assert page.count(b"Old form") == 0


def test_run_cycle_runs_every_step_in_order(app, monkeypatch):
    calls = []
    import scraper.notice_scraper as sc
    monkeypatch.setattr(sc, "scrape_all", lambda since, contact: iter(calls.append("scrape") or ["s"]))
    monkeypatch.setattr(runner, "process_pending", lambda *a, **k: iter(calls.append("process") or ["p"]))
    monkeypatch.setattr(runner, "queue_deadline_reminders", lambda: calls.append("remind") or 0)
    monkeypatch.setattr(runner, "queue_new_notice_alerts_and_tasks", lambda: calls.append("alerts") or (0, 0))
    lines = runner.run_cycle(app)
    assert calls == ["scrape", "process", "alerts", "remind"] and lines[0] == "s"


def test_a_failed_cycle_does_not_stop_the_scheduler(app, monkeypatch, caplog):
    def boom(*a, **k):
        raise RuntimeError("site down")
    monkeypatch.setattr(runner, "run_cycle", boom)
    runner.safe_cycle(app)                               # must not raise
    assert "update cycle failed" in caplog.text


def test_serve_command_registered(app):
    names = app.cli.list_commands(None) if hasattr(app.cli, "list_commands") else []
    cmds = {c for c in app.cli.commands}
    assert {"serve", "pipeline", "scrape", "process", "remind"} <= cmds
