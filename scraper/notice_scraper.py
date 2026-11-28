"""Scrape notices from the J.C. Bose UST (YMCA) notice pages into MySQL.

The site has no public API, so we read the public HTML tables (Notice | Date).
Run it inside the Flask app context:   flask --app run scrape
"""
import logging
import re
import time
from datetime import datetime
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from app import db
from app.models import Notice, NoticeFeed, url_digest

log = logging.getLogger(__name__)

BASE = "https://jcboseust.ac.in"

# (url, feed label). The label records which page a notice was seen on.
NOTICE_SOURCES = [
    ("https://jcboseust.ac.in/archive_notice?type=all", "archive_all"),
    ("https://jcboseust.ac.in/notice_page?type=all", "live_all"),
    ("https://jcboseust.ac.in/notice_page?type=examination", "live_exam"),
]

DELAY_SECONDS = 2  # be polite between requests


def user_agent(contact):
    return f"YMCA-NoticeAssistant/0.1 (MCA academic project; contact: {contact})"


# ---------- fetching ----------
def make_session(contact):
    session = requests.Session()
    session.headers["User-Agent"] = user_agent(contact)
    retry = Retry(total=3, backoff_factor=1, status_forcelist=[502, 503, 504])
    session.mount("https://", HTTPAdapter(max_retries=retry))
    return session


def allowed_by_robots(url, contact):
    rp = RobotFileParser(BASE + "/robots.txt")
    try:
        rp.read()
    except Exception:
        return True  # robots.txt unreachable: proceed, but stay polite
    return rp.can_fetch(user_agent(contact), url)


# ---------- parsing (pure functions, no network or DB) ----------
def clean_url(href, page_url):
    url = urljoin(page_url, href.strip())
    # some links look like https://host//assets/x.pdf; collapse the double slash
    return re.sub(r"(?<!:)//+", "/", url)


def file_kind(url):
    path = urlparse(url).path.lower()
    ext = path.rsplit(".", 1)[-1] if "." in path else ""
    if ext == "pdf":
        return "pdf"
    if ext in ("jpg", "jpeg", "png"):
        return "image"  # scanned notice: needs OCR later
    return "page"  # an HTML page on the site


# Cheap first-pass filter so you don't spend LLM calls on irrelevant notices.
# It is a heuristic: check it against your hand-labelled sample.
AUDIENCE_RULES = [
    ("vendor", ["tender", "rfq", "quotation", "niq", "purchase of", "repairing",
                "cleaning of", "auction", "expression of interest", "eoi", "empanelment",
                "empanel", "request for proposal", "rfp", "pre-bid", "bid document",
                "installation of", "supply of", "procurement", "construction of",
                "renovation of", "maintenance of", "quotations"]),
    ("recruitment", ["advertisement", "advt", "walk-in", "walk in", "guest faculty",
                     "scrutiny", "recruitment", "engagement of", "library trainee"]),
    ("phd", ["ph.d", "phd", "viva", "pre-submission", "pre-ph"]),
]


def guess_audience(title):
    t = title.lower()
    for label, words in AUDIENCE_RULES:
        if any(w in t for w in words):
            return label
    return "student"


def parse_notices(html, page_url):
    """Return dicts with title, url, published (a date), kind, audience."""
    soup = BeautifulSoup(html, "html.parser")
    notices = []
    for tr in soup.select("table tr"):
        cells = tr.find_all("td")
        if len(cells) < 2:
            continue  # header row or layout row
        link = cells[0].find("a", href=True)
        if not link:
            continue
        title = " ".join(link.get_text(" ", strip=True).split())
        date_text = cells[1].get_text(strip=True)
        try:
            published = datetime.strptime(date_text, "%a, %d %b %Y").date()
        except ValueError:
            log.warning("skipped row, bad date %r: %s", date_text, title[:60])
            continue
        url = clean_url(link["href"], page_url)
        notices.append({
            "title": title,
            "url": url,
            "published": published,
            "kind": file_kind(url),
            "audience": guess_audience(title),
        })
    return notices


# ---------- storage (MySQL via SQLAlchemy) ----------
def save_notices(items, feed):
    """Insert new notices and tag them with the feed. Returns the number of new notices."""
    new = 0
    for n in items:
        digest = url_digest(n["url"])
        notice = Notice.query.filter_by(url_hash=digest, published=n["published"]).first()
        if notice is None:
            notice = Notice(
                title=n["title"], url=n["url"], url_hash=digest,
                published=n["published"], kind=n["kind"], audience=n["audience"],
            )
            db.session.add(notice)
            db.session.flush()  # so a repeated row in the same page is found next time
            new += 1
        if not any(f.feed == feed for f in notice.feeds):
            notice.feeds.append(NoticeFeed(feed=feed))
    db.session.commit()
    return new


# ---------- one full cycle ----------
def scrape_all(since, contact, sources=NOTICE_SOURCES, delay=DELAY_SECONDS):
    """Fetch every source and store new notices. Yields one status line per source."""
    session = make_session(contact)
    for url, feed in sources:
        if not allowed_by_robots(url, contact):
            yield f"[{feed}] blocked by robots.txt, skipped"
            continue
        try:
            resp = session.get(url, timeout=30)
            resp.raise_for_status()
        except requests.RequestException as e:
            yield f"[{feed}] fetch failed: {e}"  # site down: just retry next cycle
            continue
        found = [n for n in parse_notices(resp.text, url) if n["published"] >= since]
        new = save_notices(found, feed)
        yield f"[{feed}] {len(found)} rows since {since}, {new} new"
        time.sleep(delay)
