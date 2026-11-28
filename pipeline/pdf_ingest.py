"""Layout-aware PDF ingestion that never passes junk text on.

Per page: use the PDF's own text; if it looks garbled or is empty, OCR the page image
(Tesseract, English + Hindi when installed). If neither is readable the page text is left
EMPTY and a warning is recorded, so garbled text can never reach the AI or a student.

Why "garbled" needs real checks: Hindi typed in legacy fonts (Kruti Dev ...) and some embedded
fonts extract as plausible-looking letters ("J.c. Boeo unlvomlty", "fo'ofo|ky;"). A simple
"are they letters?" score passes these. We also measure how much of the text is ordinary
English words, which junk almost never is.
"""
import io
import logging
import re
import unicodedata
from dataclasses import dataclass, field

log = logging.getLogger(__name__)

# ~200 very common English words plus words every university notice uses. Clean English
# notice text is ~30-45% such words; font-garbled text is ~0%.
COMMON = frozenset("""
a about above after all also an and any are as at be been before between both but by can
candidate candidates class course courses date dates day days dean department did do does
down due during each end examination examinations exam exams fee fees few for form forms from
had has have he her here his if in into is it its last late may month more must new no not
notice now of on one only or other our out over please registrar report result results
semester semesters shall she should so some student students submit such than that the their
them then there these they this those through time to under university until up upon us
was we were what when where which while who will with within would you your
admission admit all allowed also announced application apply attached below by card
certificate chairperson changed committee concerned conducted controller copy department
director every following forwarded further hereby information informed instructions issued
kindly marks note notified office order pay payment programme programmes provided regarding
related schedule scholarship science technology theory practical time table timetable
unless warden whom without year years
""".split())

_PRIVATE_USE = re.compile("[-�]")
_INTRA_PUNCT = re.compile(r"[A-Za-z][;'|\[\]{}`~^\\][A-Za-z]")   # "fo'ofo|ky;"
_LATIN_WORD = re.compile(r"[A-Za-z]+")
_DEVANAGARI = re.compile("[ऀ-ॿ]")


@dataclass
class Page:
    number: int
    text: str
    tables: list = field(default_factory=list)
    ocr_used: bool = False
    quality: float = 0.0


@dataclass
class Document:
    pages: list
    warnings: list = field(default_factory=list)

    @property
    def text(self):
        return "\n\n".join(f"[PAGE {p.number}]\n{p.text}" for p in self.pages)

    @property
    def ocr_pages(self):
        return [p.number for p in self.pages if p.ocr_used]


def clean(text):
    """Normalise ligatures (ﬁ -> fi), join words split by a hyphen at a line end, tidy spaces."""
    text = unicodedata.normalize("NFKC", text or "")
    text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)
    text = re.sub(r"[ \t ]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def english_coverage(text):
    """Share of Latin-letter words that are ordinary English/notice words; None if too short."""
    words = [w.lower() for w in _LATIN_WORD.findall(text or "")]
    if len(words) < 40:
        return None
    return sum(1 for w in words if w in COMMON) / len(words)


def looks_garbled(text):
    """True if the page text is empty, too thin, or shows font-encoding junk."""
    t = text or ""
    if len(t.strip()) < 40:
        return True
    n = len(t)
    if "(cid:" in t or len(_PRIVATE_USE.findall(t)) / n > 0.01:
        return True
    if len(_INTRA_PUNCT.findall(t)) / n * 1000 > 3:
        return True
    words = [w for w in _LATIN_WORD.findall(t) if len(w) >= 3]
    if len(words) >= 30:
        if sum(1 for w in words if not re.search(r"[aeiouyAEIOUY]", w)) / len(words) > 0.25:
            return True
    if len(_DEVANAGARI.findall(t)) / n > 0.3:      # real Unicode Hindi is fine
        return False
    cov = english_coverage(t)
    return cov is not None and cov < 0.08


def text_quality(text):
    """0.0 (unusable) to 1.0 (clean). Compatible with older callers."""
    if looks_garbled(text):
        return 0.0
    cov = english_coverage(text)
    return 0.7 if cov is None else min(1.0, 0.5 + cov)


def _pymupdf():
    try:
        import pymupdf
        return pymupdf
    except ImportError:  # older PyMuPDF
        import fitz
        return fitz


def _ocr(page, mu, language=None):
    import os
    import pytesseract
    from PIL import Image

    cmd = os.getenv("TESSERACT_CMD")      # e.g. C:\\Program Files\\Tesseract-OCR\\tesseract.exe
    if cmd:
        pytesseract.pytesseract.tesseract_cmd = cmd
    if language is None:
        try:
            have = set(pytesseract.get_languages())
        except Exception:
            have = {"eng"}
        language = "+".join(x for x in ("eng", "hin") if x in have) or "eng"
    pix = page.get_pixmap(matrix=mu.Matrix(2.5, 2.5), alpha=False)
    image = Image.open(io.BytesIO(pix.tobytes("png")))
    return clean(pytesseract.image_to_string(image, lang=language, config="--psm 3"))


def _word_overlap(a, b):
    """Jaccard overlap of the longer words in two readings of the same page (0..1)."""
    wa = {w.lower() for w in _LATIN_WORD.findall(a) if len(w) >= 4}
    wb = {w.lower() for w in _LATIN_WORD.findall(b) if len(w) >= 4}
    return len(wa & wb) / len(wa | wb) if wa | wb else 1.0


CROSSCHECK_BELOW = 0.5   # pages whose text is less "English-like" than this get a second reading


def _tables(page):
    """Tables as row lists. They repeat text that is also in the page text; kept because
    native text can lose which cell belongs to which column."""
    out = []
    for t in page.find_tables().tables:
        rows = [[str(c or "").strip() for c in row] for row in t.extract()]
        if len(rows) >= 2 and max(len(r) for r in rows) >= 2:
            out.append(rows)
    return out


def parse_pdf(data, ocr_enabled=True, max_pages=25, ocr_language=None):
    mu = _pymupdf()
    doc = mu.open(stream=data, filetype="pdf")
    pages, warnings = [], []
    total = doc.page_count
    if total > max_pages:
        warnings.append(f"PDF has {total} pages; only the first {max_pages} were read.")
    for index in range(min(total, max_pages)):
        page = doc[index]
        no = index + 1
        native = clean(page.get_text("text", sort=True))
        chosen, used = native, False
        if looks_garbled(native):
            if ocr_enabled:
                try:
                    candidate = _ocr(page, mu, ocr_language)
                    if not looks_garbled(candidate):
                        chosen, used = candidate, True
                    else:
                        chosen = ""
                        warnings.append(f"Page {no}: not readable even with OCR; verify original.")
                except (ImportError, RuntimeError, OSError) as exc:
                    chosen = ""
                    warnings.append(f"Page {no}: text unreadable and OCR unavailable "
                                    f"({type(exc).__name__}); verify original.")
            else:
                chosen = ""
                warnings.append(f"Page {no}: text unreadable; verify original.")
        elif ocr_enabled:
            # Readable-looking text can still hide wrong letters (bad font mapping). When it is
            # less English-like than normal, read the page image too and compare.
            cov = english_coverage(native)
            if cov is not None and cov < CROSSCHECK_BELOW:
                try:
                    other = _ocr(page, mu, ocr_language)
                    if _word_overlap(native, other) < 0.6:
                        ocov = english_coverage(other)
                        if ocov is not None and not looks_garbled(other) and ocov > cov + 0.1:
                            chosen, used = other, True
                        warnings.append(f"Page {no}: text layer and OCR disagree; verify original.")
                except (ImportError, RuntimeError, OSError):
                    pass  # no OCR available: keep the text layer
        tables = []
        if chosen and not used:
            try:
                tables = _tables(page)
            except Exception as exc:
                warnings.append(f"Page {no}: table extraction unavailable ({type(exc).__name__})")
        lines = []
        for i, table in enumerate(tables, 1):
            lines.append(f"[TABLE {i} PAGE {no}: rows repeat the page text above]")
            lines.extend(" | ".join(row) for row in table)
        text = chosen + ("\n" + "\n".join(lines) if lines else "")
        pages.append(Page(no, text, tables, used, text_quality(chosen)))
    doc.close()
    return Document(pages, warnings)


def render_pages(data, max_pages=6, dpi=130):
    """PNG image of each page (first `max_pages`), so an AI that can see can read scans and tables."""
    try:
        mu = _pymupdf()
        out = []
        with mu.open(stream=data, filetype="pdf") as doc:
            for page in list(doc)[:max_pages]:
                out.append(page.get_pixmap(dpi=dpi).tobytes("png"))
        return out
    except Exception:
        return []
