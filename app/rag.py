"""Builds the assistant's knowledge base (RAG index) from official sources.

Two sources are indexed:
  * every stored notice (its verified summary/deadline first, then the full text), and
  * a fixed list of official portal pages of the university (admission, academic calendar,
    holidays, ordinances, hostel, examination office ...).

Each source is split into passages ("chunks") and each passage gets an embedding from Gemini, which
understands Hindi and English, so a Hindi question can find an English passage. Without a Gemini key
(or if embedding fails) the passages are still stored and searched by keywords.

Nothing here changes notices or students; it only reads them and fills `knowledge_chunks`.
"""
import hashlib
import logging
import math
import os
import re
import time
from datetime import datetime, timedelta, timezone

import requests
from bs4 import BeautifulSoup

from app import db
from app.models import KnowledgeChunk, Notice

log = logging.getLogger(__name__)

CHUNK_CHARS = 900
CHUNK_OVERLAP = 150
MAX_PAGE_CHARS = 40000
EMBED_BATCH = 50

# Official pages of jcboseust.ac.in that answer student questions. Override with PORTAL_PAGES in .env
# (comma or newline separated). Only these pages are fetched; nothing is crawled beyond the list.
DEFAULT_PORTAL_PAGES = [
    "https://jcboseust.ac.in/admission/2026-27",
    "https://jcboseust.ac.in/academic-calendar",
    "https://jcboseust.ac.in/holidays-list",
    "https://jcboseust.ac.in/undergraduate-programme",
    "https://jcboseust.ac.in/student-window",
    "https://jcboseust.ac.in/student_policies",
    "https://jcboseust.ac.in/entitlement",
    "https://jcboseust.ac.in/coe-office",
    "https://www.jcboseust.ac.in/assets/uploads/media/Exam_Ordianance2712.pdf",
    "https://jcboseust.ac.in/accounts",
    "https://jcboseust.ac.in/hostel-officess",
    "https://jcboseust.ac.in/Girls's_Hostel",
    "https://jcboseust.ac.in/health-centre",
    "https://jcboseust.ac.in/proctor",
    "https://jcboseust.ac.in/affiliation-and-registration",
    "https://jcboseust.ac.in/student-grievance",
    "https://jcboseust.ac.in/rules-circulars",
    "https://jcboseust.ac.in/downloads",
    "https://jcboseust.ac.in/department/Computer_Application",
    "https://jcboseust.ac.in/cell/Training_Placement/",
    "https://jcboseust.ac.in/contactofficers",
    "https://jcboseust.ac.in/contact_us",
]


def portal_pages():
    raw = os.getenv("PORTAL_PAGES", "")
    urls = [u.strip() for u in re.split(r"[,\n]", raw) if u.strip()]
    return urls or DEFAULT_PORTAL_PAGES


# ------------------------------------------------------------------ chunking
def chunk_text(text, size=CHUNK_CHARS, overlap=CHUNK_OVERLAP):
    """Pack lines into passages of about `size` characters. Lines are never cut unless a single line
    is longer than a passage, so table rows and sentences stay together. Passages overlap a little
    so an answer that sits on a boundary is still found."""
    lines = []
    for raw in (text or "").splitlines():
        line = re.sub(r"[ \t]+", " ", raw).strip()
        while len(line) > size:                      # a very long line: cut at a space
            cut = line.rfind(" ", 0, size)
            cut = cut if cut > size // 2 else size
            lines.append(line[:cut].strip())
            line = line[cut:].strip()
        if line:
            lines.append(line)
    chunks, cur = [], []
    length = 0
    for line in lines:
        if cur and length + len(line) + 1 > size:
            chunks.append("\n".join(cur))
            tail, kept = [], 0
            for prev in reversed(cur):               # carry the last lines into the next passage
                if kept + len(prev) > overlap:
                    break
                tail.insert(0, prev)
                kept += len(prev) + 1
            cur, length = tail, kept
        cur.append(line)
        length += len(line) + 1
    if cur:
        chunks.append("\n".join(cur))
    return chunks


def _hash(text):
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- embeddings
def embeddings_enabled():
    from pipeline import llm
    return os.getenv("RAG_EMBEDDINGS", "1") != "0" and llm.provider() == "gemini" and bool(os.getenv("GEMINI_API_KEY"))


def _unit(vec):
    norm = math.sqrt(sum(x * x for x in vec)) or 1.0
    return [x / norm for x in vec]


def embed_texts(texts, task="RETRIEVAL_DOCUMENT"):
    """Gemini embeddings (unit length), one per text, or None for all if embedding is unavailable."""
    if not texts or not embeddings_enabled():
        return None
    from pipeline import llm

    model = os.getenv("GEMINI_EMBED_MODEL", "gemini-embedding-001")
    dims = int(os.getenv("RAG_EMBED_DIMS", "768"))
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:batchEmbedContents"
    out = []
    try:
        for i in range(0, len(texts), EMBED_BATCH):
            batch = texts[i:i + EMBED_BATCH]
            body = llm._request(
                url, {"x-goog-api-key": os.environ["GEMINI_API_KEY"]},
                {"requests": [{"model": f"models/{model}", "content": {"parts": [{"text": t[:6000]}]},
                               "taskType": task, "outputDimensionality": dims} for t in batch]})
            vectors = [e["values"] for e in body["embeddings"]]
            if len(vectors) != len(batch):
                raise ValueError("embedding count mismatch")
            out += [_unit(v) for v in vectors]
    except Exception as exc:
        log.warning("embedding failed, keyword search only: %s", str(exc)[:300])
        return None
    return out


# -------------------------------------------------------------------- notices
def _notice_header(n):
    """The verified facts of a notice, as the first passage: what the assistant should trust most."""
    lines = [n.title, f"Published: {n.published:%d %b %Y}"]
    if n.category:
        lines.append(f"Category: {n.category}")
    if n.summary:
        lines.append(f"Summary: {n.summary}")
    if n.required_action:
        lines.append(f"Required action: {n.required_action}")
    if n.deadline:
        lines.append(f"Deadline: {n.deadline:%d %b %Y}")
        if n.deadline_evidence:
            lines.append(f"From the notice: \"{n.deadline_evidence}\"")
    if n.required_documents:
        lines.append("Documents: " + ", ".join(n.required_documents))
    return "\n".join(lines)


def _notice_source_text(n):
    return _notice_header(n) + "\n\n" + (n.notice_text or "")


def _store(source_type, title, texts, content_hash, notice_id=None, url=None, published=None):
    """Replace the passages of one source (never append, so re-indexing cannot duplicate)."""
    q = KnowledgeChunk.query.filter_by(source_type=source_type)
    q = q.filter_by(notice_id=notice_id) if notice_id else q.filter_by(source_url=url)
    q.delete()
    vectors = embed_texts([f"{title}\n{t}" for t in texts])
    for i, t in enumerate(texts):
        db.session.add(KnowledgeChunk(
            source_type=source_type, notice_id=notice_id, source_url=url, title=title[:500],
            chunk_index=i, text=t, content_hash=content_hash, published=published,
            embedding=vectors[i] if vectors else None))
    db.session.commit()


def index_notices(limit=200):
    """Index notices that are new or changed. Returns (indexed, skipped)."""
    done = skipped = 0
    have = {}
    for nid, h in db.session.query(KnowledgeChunk.notice_id, KnowledgeChunk.content_hash).filter(
            KnowledgeChunk.source_type == "notice").distinct():
        have[nid] = h
    for n in Notice.query.filter(Notice.processing_status.in_(("done", "skipped"))) \
            .order_by(Notice.published.desc(), Notice.id.desc()):
        if not (n.notice_text or n.summary):
            continue
        text = _notice_source_text(n)
        h = _hash(text)
        if have.get(n.id) == h:
            skipped += 1
            continue
        if done >= limit:
            break
        header = _notice_header(n)
        passages = [header] + chunk_text(n.notice_text or "")
        _store("notice", n.title, passages, h, notice_id=n.id, published=n.published)
        done += 1
    return done, skipped


def embed_missing(limit=300):
    """Passages stored without a vector (the embedding service was down or unconfigured) get one now."""
    if not embeddings_enabled():
        return 0
    rows = KnowledgeChunk.query.filter(KnowledgeChunk.embedding.is_(None)).limit(limit).all()
    vectors = embed_texts([f"{r.title}\n{r.text}" for r in rows]) if rows else None
    if not vectors:
        return 0
    for r, v in zip(rows, vectors):
        r.embedding = v
    db.session.commit()
    return len(rows)


# ---------------------------------------------------------------- portal pages
def page_text(html):
    """Readable text of an HTML page: no menus, scripts or footers; Hindi and English both kept."""
    soup = BeautifulSoup(html, "html.parser")
    title = (soup.title.string or "").strip() if soup.title and soup.title.string else ""
    for tag in soup(["script", "style", "noscript", "nav", "footer", "header", "form", "svg", "iframe"]):
        tag.decompose()
    main = soup.find("main") or soup.find(id=re.compile("content|main", re.I)) or soup.body or soup
    lines = []
    for el in main.find_all(["h1", "h2", "h3", "h4", "p", "li", "tr", "td", "th", "div", "span", "a"]):
        if el.name in ("div", "span", "a") and el.find(["p", "li", "tr", "div", "h1", "h2", "h3"]):
            continue                                 # its children carry the text
        if el.name in ("td", "th") and el.find_parent("tr"):
            continue                                 # rows are joined below
        txt = " | ".join(c.get_text(" ", strip=True) for c in el.find_all(["td", "th"])) \
            if el.name == "tr" else el.get_text(" ", strip=True)
        txt = re.sub(r"\s+", " ", txt).strip()
        if txt and (not lines or lines[-1] != txt):
            lines.append(txt)
    return title, "\n".join(lines)[:MAX_PAGE_CHARS]


def _fetch_page(session, url):
    r = session.get(url, timeout=30)
    r.raise_for_status()
    if url.lower().endswith(".pdf") or "pdf" in (r.headers.get("content-type") or "").lower():
        from pipeline.pdf_ingest import parse_pdf
        doc = parse_pdf(r.content, ocr_enabled=False, max_pages=40)
        name = url.rsplit("/", 1)[-1].replace("_", " ").rsplit(".", 1)[0]
        return name, "\n".join(p.text for p in doc.pages)[:MAX_PAGE_CHARS]
    r.encoding = r.apparent_encoding if not r.encoding or r.encoding.lower() == "iso-8859-1" else r.encoding
    return page_text(r.text)


def pages_due(hours=None):
    hours = float(os.getenv("PORTAL_REFRESH_HOURS", "24")) if hours is None else hours
    newest = db.session.query(db.func.max(KnowledgeChunk.fetched_at)).filter(
        KnowledgeChunk.source_type == "page").scalar()
    if newest is None:
        return True
    return datetime.now(timezone.utc).replace(tzinfo=None) - newest > timedelta(hours=hours)


def index_pages(contact, delay=2.0, urls=None):
    """Fetch the official pages politely (robots.txt, delay) and index the ones that changed.
    Yields status lines."""
    from scraper.notice_scraper import allowed_by_robots, make_session

    session = make_session(contact)
    for url in (urls or portal_pages()):
        try:
            if not allowed_by_robots(url, contact):
                yield f"[page] blocked by robots.txt, skipped: {url}"
                continue
            title, text = _fetch_page(session, url)
            if len(text) < 80:
                yield f"[page] almost no text, skipped: {url}"
                continue
            h = _hash(text)
            old = KnowledgeChunk.query.filter_by(source_type="page", source_url=url).first()
            if old and old.content_hash == h:
                KnowledgeChunk.query.filter_by(source_type="page", source_url=url).update(
                    {"fetched_at": datetime.now(timezone.utc).replace(tzinfo=None)})
                db.session.commit()
                yield f"[page] unchanged: {url}"
            else:
                _store("page", title or url, chunk_text(text), h, url=url)
                yield f"[page] indexed: {title or url}"
        except Exception as exc:
            db.session.rollback()
            yield f"[page] failed ({type(exc).__name__}): {url}"
        time.sleep(delay)


def index_all(contact, include_pages=None):
    """One indexing pass used by the update cycle and by `flask index`. Yields status lines."""
    done, skipped = index_notices()
    yield f"assistant index: {done} notices indexed, {skipped} unchanged"
    if include_pages is None:
        include_pages = os.getenv("RAG_INDEX_PAGES", "1") != "0" and pages_due()
    if include_pages:
        yield from index_pages(contact)
    filled = embed_missing()
    if filled:
        yield f"assistant index: {filled} passages embedded late"