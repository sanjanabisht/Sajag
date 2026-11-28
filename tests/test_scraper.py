"""Offline tests: no network, no MySQL (uses an in-memory SQLite DB for speed)."""
from datetime import date

from app.models import Notice
from scraper.notice_scraper import parse_notices, save_notices

PAGE = "https://jcboseust.ac.in/notice_page?type=all"

HTML = """
<table>
<tr><th>Notice</th><th>Date</th></tr>
<tr><td><a href="https://jcboseust.ac.in/assets/files/Datesheet_UG.pdf"><img src="/static/new.gif"> Tentative Date-sheet for UG END-Semester Examination Dec-2026</a></td><td>Wed, 14 Oct 2026</td></tr>
<tr><td><a href="/assets/files/SAC_Notification_1.jpeg">Regarding 4th Meeting of SWAYAM Advisory Committee</a></td><td>Tue, 28 Jul 2026</td></tr>
<tr><td><a href="https://jcboseust.ac.in//assets/files/Ombudsperson.pdf">Ombudsperson notice</a></td><td>Tue, 10 Mar 2026</td></tr>
<tr><td><a href="https://jcboseust.ac.in/gold_medals">Invite applications for Vice-Chancellor Gold Medal</a></td><td>Fri, 07 Aug 2026</td></tr>
<tr><td><a href="https://jcboseust.ac.in/assets/files/MBA.pdf">Revision of Marks of MBA Entrance Examination -2026</a></td><td>Fri, 24 Jul 2026</td></tr>
<tr><td><a href="https://jcboseust.ac.in/assets/files/MBA.pdf">Revision of Marks of MBA Entrance Examination -2026</a></td><td>Mon, 20 Jul 2026</td></tr>
<tr><td><a href="https://jcboseust.ac.in/assets/files/Tender.pdf">RFQ for purchase of Laptops</a></td><td>Tue, 26 May 2026</td></tr>
<tr><td><a href="https://jcboseust.ac.in/assets/files/Fee.pdf">Revised Fee Notice</a></td><td>Tue, 07 Jul 2026</td></tr>
<tr><td><a href="https://jcboseust.ac.in/assets/files/Fee.pdf">Revised Fee Notice</a></td><td>Tue, 07 Jul 2026</td></tr>
<tr><td><a href="https://jcboseust.ac.in/assets/files/Viva.pdf">Final Ph.D. Viva-voce of Ms. X</a></td><td>Thu, 24 Sep 2026</td></tr>
<tr><td><a href="https://jcboseust.ac.in/assets/files/bad.pdf">Bad date row</a></td><td>soon</td></tr>
</table>"""


def test_parse_rows():
    items = parse_notices(HTML, PAGE)
    assert len(items) == 10  # the bad-date row is skipped
    by_title = {i["title"]: i for i in items}
    assert items[0]["published"] == date(2026, 10, 14)
    assert items[0]["audience"] == "student"
    assert items[1]["url"] == "https://jcboseust.ac.in/assets/files/SAC_Notification_1.jpeg"
    assert items[1]["kind"] == "image"
    assert "//assets" not in items[2]["url"]          # double slash fixed
    assert items[3]["kind"] == "page"
    assert by_title["RFQ for purchase of Laptops"]["audience"] == "vendor"
    assert by_title["Final Ph.D. Viva-voce of Ms. X"]["audience"] == "phd"


def test_save_dedupes_and_tags_feeds(app):
    items = parse_notices(HTML, PAGE)
    assert save_notices(items, "live_all") == 9       # repeated Fee row counted once
    assert save_notices(items, "live_all") == 0       # second run adds nothing
    assert save_notices(items[:1], "live_exam") == 0  # same notice, extra feed tag
    assert Notice.query.count() == 9
    first = Notice.query.filter_by(published=date(2026, 10, 14)).one()
    assert sorted(f.feed for f in first.feeds) == ["live_all", "live_exam"]
    # same file re-used on two dates stays as two notices
    assert Notice.query.filter_by(kind="pdf", title="Revision of Marks of MBA Entrance Examination -2026").count() == 2


def test_pages(app):
    save_notices(parse_notices(HTML, PAGE), "live_all")
    client = app.test_client()

    # "/" is now the landing page; the public JSON list keeps the audience filter
    assert client.get("/").status_code == 200
    titles = [n["title"] for n in client.get("/api/notices").get_json()]
    assert any("Date-sheet" in t for t in titles)
    assert not any("RFQ for purchase" in t for t in titles)   # vendor hidden by default

    titles = [n["title"] for n in client.get("/api/notices?audience=all&q=laptops").get_json()]
    assert any("RFQ for purchase" in t for t in titles)

    r = client.get("/api/notices?audience=phd")
    data = r.get_json()
    assert len(data) == 1 and data[0]["audience"] == "phd"
    assert data[0]["feeds"] == ["live_all"]
