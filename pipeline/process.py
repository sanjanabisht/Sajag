"""Fetch each pending notice, read it carefully, and fill in the notices table."""
import hashlib
import logging
from datetime import datetime, timezone

from bs4 import BeautifulSoup

from app import db
from app.models import Notice, NoticeApplicability, NoticeEligibility
from scraper.notice_scraper import make_session

from .extract import extract
from . import llm
from .pdf_ingest import parse_pdf, render_pages

log = logging.getLogger(__name__)
MAX_BYTES = 30 * 1024 * 1024
SKIP_AUDIENCES = {"recruitment", "vendor"}  # not for students
IMAGE_KINDS = {"image", "jpg", "jpeg", "png", "webp"}


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _download(url, session):
    with session.get(url, timeout=60, stream=True) as resp:
        resp.raise_for_status()
        data = resp.raw.read(MAX_BYTES + 1, decode_content=True)
    if len(data) > MAX_BYTES:
        raise ValueError("Notice is larger than 30 MB")
    return data, hashlib.sha256(data).hexdigest()


def read_bytes(data, kind, want_images=False):
    """Returns (page_texts, warnings, ocr_pages, page_images)."""
    kind = (kind or "").lower()
    if kind == "pdf":
        doc = parse_pdf(data)
        images = render_pages(data) if want_images else []
        return [p.text for p in doc.pages], list(doc.warnings), list(doc.ocr_pages), images
    if kind in IMAGE_KINDS:
        raise ValueError("Image notice needs an OCR path of its own")
    return [BeautifulSoup(data, "html.parser").get_text("\n", strip=True)], [], [], []


def fetch_document(url, kind, session):
    """Return (page_texts, sha256, warnings, ocr_pages). Download is bounded to 30 MB."""
    data, digest = _download(url, session)
    pages, warnings, ocr, _ = read_bytes(data, kind)
    return pages, digest, warnings, ocr


def fetch_text(url, kind, session):
    """Compatibility wrapper for older callers."""
    pages, digest, _, _ = fetch_document(url, kind, session)
    return "\n\n".join(pages), digest


def _looks_like_same_title(a, b):
    """Accept a corrected title only if it is nearly the same words (guards against a wrong rewrite)."""
    import difflib
    return difflib.SequenceMatcher(None, a.lower(), b.lower()).ratio() >= 0.8


def apply_extraction(notice, result):
    for key in ("category", "summary", "required_action", "deadline", "deadline_evidence",
                "eligibility_summary", "needs_verification", "verification_notes",
                "extraction_method"):
        setattr(notice, key, result.get(key))
    notice.required_documents = result["required_documents"] or None
    notice.structured_facts = result.get("structured_facts") or None
    if result.get("audience") == "vendor" and notice.audience == "student":
        notice.audience = "vendor"   # the AI found nothing for students in it
    fixed = result.get("clean_title")
    if fixed and fixed != notice.title and _looks_like_same_title(fixed, notice.title):
        notice.title = fixed[:500]  # the scraped title had OCR-style typos
    # replace, never append, so re-processing can't create duplicates
    notice.applicability[:] = [NoticeApplicability(**r) for r in result["applicability"]]
    notice.eligibility[:] = [NoticeEligibility(**r) for r in result["eligibility"]]


def process_notice(notice, text=None, content_hash=None, use_llm=True, pages=None,
                   warnings=None, ocr_pages=None, images=None):
    """Process one notice. Pass `text` or `pages` to skip the download (used by tests)."""
    if notice.audience in SKIP_AUDIENCES:
        notice.processing_status, notice.processed_at = "skipped", _now()
        return
    if text is None and pages is None:
        raise ValueError("text or pages required")
    pages = pages if pages is not None else [text]
    text = "\n\n".join(pages)
    if content_hash:
        notice.content_hash = content_hash
    notice.notice_text = text or None
    if not text.strip():
        notice.processing_status = "skipped"
        notice.needs_verification = True
        notice.extraction_method = "none"
        notice.verification_notes = ("No readable text (scan or damaged file). "
                                     + " ".join(warnings or []) + " Open the original notice.").strip()
    else:
        apply_extraction(notice, extract(text, notice.title, use_llm=use_llm, pages=pages,
                                         warnings=warnings, ocr_pages=ocr_pages, images=images))
        notice.processing_status = "done"  # processed; needs_verification says how far to trust it
    notice.processing_error = None
    notice.processed_at = _now()


def process_pending(contact, limit=25, retry_failed=False, use_llm=True, session=None):
    """Process up to `limit` notices, newest first. Yields one status line each."""
    statuses = ["pending"] + (["failed"] if retry_failed else [])
    todo = (Notice.query.filter(Notice.processing_status.in_(statuses))
            .order_by(Notice.published.desc()).limit(limit).all())
    session = session or make_session(contact)
    for n in todo:
        try:
            if n.audience in SKIP_AUDIENCES:
                process_notice(n)
            elif (n.kind or "").lower() in IMAGE_KINDS:
                n.processing_status, n.needs_verification = "skipped", True
                n.extraction_method = "none"
                n.verification_notes = "Image notice: open the original."
                n.processed_at = _now()
            else:
                data, digest = _download(n.url, session)
                pages, warnings, ocr, images = read_bytes(
                    data, n.kind, want_images=use_llm and llm.vision_available())
                process_notice(n, pages=pages, content_hash=digest, warnings=warnings,
                               ocr_pages=ocr, use_llm=use_llm, images=images)
        except Exception as e:  # one bad file must not stop the rest
            db.session.rollback()
            n = db.session.get(Notice, n.id)
            n.processing_status = "failed"
            n.processing_error = f"{type(e).__name__}: {e}"[:500]
            n.processed_at = _now()
            log.exception("failed notice %s", n.id)
        db.session.commit()
        yield f"{n.processing_status:8} {n.title[:70]}"
