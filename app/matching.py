

"""Decide whether a notice applies to a student: relevant, possible (verify) or not matched.

Never says "relevant" unless the notice's audience is known AND every condition could be checked.
Unknown means "possible", so students are told to check the original notice.
"""
import re
from datetime import date

RELEVANT, POSSIBLE, NOT_MATCHED = "relevant", "possible", "not_matched"
LABELS = {RELEVANT: "Relevant", POSSIBLE: "Possibly relevant: verify details",
          NOT_MATCHED: "Not matched"}
_ORDER = {RELEVANT: 0, POSSIBLE: 1, NOT_MATCHED: 2}


def _academic_year_start(today=None):
    today = today or date.today()
    return today.year if today.month >= 7 else today.year - 1   # AY 2026-27 starts in July 2026


def student_admission_year(p, today=None):
    """The year the student joined: the saved value, or worked out from their semester
    (semester 3 in AY 2026-27 means second year, so admitted in 2025). Lateral entry: set it in the profile."""
    if p.admission_year:
        return p.admission_year
    if p.semester:
        return _academic_year_start(today) - ((p.semester + 1) // 2 - 1)
    return None


_BATCH = re.compile(r"\badmitted\b.{0,80}?\b(20\d{2})\s*[-\u2013/]\s*(?:\d{2}|\d{4})\b", re.I | re.S)


def _clearly_other_batch(notice, profile):
    """Title like 'students admitted ... in AY 2026-27' is for that batch only."""
    m = _BATCH.search(notice.title or "")
    have = student_admission_year(profile)
    return bool(m and have and int(m.group(1)) != have)


def _clearly_other_institution(notice, profile):
    """Title says 'Affiliated Institutes' but the student is at the university's own department (UTD),
    or the title says UTD and the student is at an affiliated college."""
    title = notice.title or ""
    affiliated = re.search(r"\baffiliated\b", title, re.I)
    utd = re.search(r"\bUTDs?\b", title)
    if profile.institution_type == "utd":
        return bool(affiliated and not utd)
    if profile.institution_type == "affiliated":
        return bool(utd and not affiliated)
    return False


def _row_matches(row, p):
    checks = [("institution_type", p.institution_type), ("course", p.course),
              ("department", p.department), ("semester", p.semester),
              ("admission_year", student_admission_year(p))]
    for field, have in checks:
        want = getattr(row, field)
        if want is not None and want != have:
            return False
    return True


def _norm(v):
    return (v or "").strip().lower()


def _eligibility_state(e, p):
    """'ok', 'unknown' (can't tell) or 'fail' for one eligibility condition."""
    if e.needs_manual_verification:
        return "unknown"
    t, want = e.criterion_type, _norm(e.criterion_value)
    if not want:
        return "unknown"
    if t == "gender":
        if _norm(p.gender) in ("", "prefer not to say", "other"):
            return "unknown"
        return "ok" if _norm(p.gender) == want else "fail"
    if t == "category":
        if not p.category:
            return "unknown"
        return "ok" if _norm(p.category) == want else "fail"
    if t == "residence":
        return "ok" if _norm(p.residence) == want else "fail"
    if t == "backlog":
        return "ok" if (p.has_backlogs if want == "yes" else not p.has_backlogs) else "fail"
    return "unknown"


_UG = {"B.Tech", "BCA", "BBA", "B.Com", "BSW", "B.Sc", "BA", "B.Voc", "Diploma"}
_PG = {"M.Tech", "MCA", "MBA", "M.Sc", "MA", "PG Diploma", "Ph.D."}


def _clearly_other_course(notice, profile):
    """True when the title (or, if the title names no course, the opening of the text) names
    courses/levels and the student's own is not among them. Used for notices whose audience the
    system could not read, so a Master's student is not shown a B.Tech-only notice."""
    import re
    from pipeline.extract import find_courses

    heads = [notice.title or "", (notice.notice_text or "")[:1500]]
    for head in heads:
        named = set(find_courses(head))
        if named:
            return profile.course not in named
        ug = re.search(r"\b(UG|under[- ]?graduate)\b", head, re.I)
        pg = re.search(r"\b(PG|post[- ]?graduate)\b", head, re.I)
        if ug and not pg:
            return profile.course not in _UG
        if pg and not ug:
            return profile.course not in _PG
    return False


def worse(a, b):
    return a if _ORDER[a] >= _ORDER[b] else b


def _ai_facts(notice):
    """What the AI recorded about the notice, or None if it was read by rules only (or not yet)."""
    facts = notice.structured_facts
    if notice.processing_status == "done" and isinstance(facts, dict) and facts.get("source") == "ai":
        return facts
    return None


def _title_names_student(notice, p):
    """True when the notice's own title says it is for all UG and PG courses (or all courses) AND
    lists this student's semester. The title is printed by the university, so when stored audience
    rows are narrower than it (e.g. only B.Tech), the rows are the part to doubt."""
    import re
    t = (notice.title or "").lower()
    both = bool(re.search(r"\bug\b.{0,12}\bpg\b|\bpg\b.{0,12}\bug\b|all (courses|programmes|programs)", t))
    if not both or p.semester is None:
        return False
    sems = {int(x) for x in re.findall(r"(\d)\s*(?:st|nd|rd|th)", t)}
    return p.semester in sems


def title_excludes_student(notice, p):
    """'... (except 1st semester)' / 'excluding B.Tech': the title names who is left out."""
    import re
    from pipeline.extract import find_courses, find_semesters

    m = re.search(r"\b(?:except|excluding|other than|apart from)\b([^()]{0,60})", notice.title or "", re.I)
    if not m:
        return False
    clause = m.group(1)
    sems, courses = find_semesters(clause), find_courses(clause)
    if courses and p.course in courses:
        return not sems or p.semester in sems
    return bool(sems) and not courses and p.semester in sems

def _roll_list_state(notice, profile):
    from pipeline.extract import is_student_list, roll_numbers
    roll = "".join(ch for ch in (getattr(profile, "roll_number", None) or "") if ch.isdigit())
    text = notice.notice_text
    if not roll or notice.processing_status != "done" or not text or not is_student_list(text):
        return None
    if roll in roll_numbers(text):
        return "listed"
    notes = (notice.verification_notes or "").lower()
    clean = (notice.extraction_method == "text"
             and not any(w in notes for w in ("unreadable", "not readable", "disagree", "only the first")))
    return "absent" if clean else None

def _confirmed_ids(user_id):
    """Notices this student marked "this applies to me" (cached for the request)."""
    try:
        from flask import g, has_app_context
        if not user_id or not has_app_context():
            return frozenset()
        cache = g.__dict__.setdefault("_applies_cache", {})
        if user_id not in cache:
            from .models import NoticeFeedback
            cache[user_id] = {nid for (nid,) in NoticeFeedback.query.with_entities(
                NoticeFeedback.notice_id).filter_by(user_id=user_id, kind="applies")}
        return cache[user_id]
    except Exception:
        return frozenset()


def relevance(notice, profile):
    """Relevance for one student. A "possible" notice the student confirmed counts as relevant."""
    state = _base_relevance(notice, profile)
    if state == POSSIBLE and notice.id in _confirmed_ids(getattr(profile, "user_id", None)):
        return RELEVANT
    return state

def _base_relevance(notice, profile):
    """Compare the notice's recorded audience with the student's profile.

    When the AI read the notice, its record decides. Title-based guesses are only a backup.
    """
    from scraper.notice_scraper import guess_audience

    if title_excludes_student(notice, profile):
        return NOT_MATCHED

    facts = _ai_facts(notice)
    rows = notice.applicability
    audience = notice.audience

    if audience == "student" and not facts:
        audience = guess_audience(notice.title or "")

    if audience in ("recruitment", "vendor"):
        return NOT_MATCHED

    if notice.audience == "phd" and profile.course != "Ph.D.":
        return NOT_MATCHED

    if not facts or (rows and not any(r.admission_year for r in rows)):
        if _clearly_other_batch(notice, profile):
            return NOT_MATCHED

    if not facts or (rows and not any(r.institution_type for r in rows)):
        if _clearly_other_institution(notice, profile):
            return NOT_MATCHED

    # Check specific student roll-number lists
    listed = _roll_list_state(notice, profile)

    if listed == "listed":
        return RELEVANT

    if listed == "absent":
        return NOT_MATCHED

    if notice.processing_status != "done":
        return NOT_MATCHED if _clearly_other_course(
            notice, profile
        ) else POSSIBLE

    if not rows:
        if facts and facts.get("audience_type") == "everyone":
            pass
        elif facts:
            return POSSIBLE
        else:
            return NOT_MATCHED if _clearly_other_course(
                notice, profile
            ) else POSSIBLE

    elif not any(_row_matches(r, profile) for r in rows):
        if not _title_names_student(notice, profile):
            return NOT_MATCHED

    result = RELEVANT

    for e in notice.eligibility:
        if not e.is_mandatory:
            continue

        if e.criterion_type in ("other", "income") or not e.criterion_value:
            continue

        state = _eligibility_state(e, profile)

        if state == "fail":
            return NOT_MATCHED

        if state == "unknown":
            result = POSSIBLE

    return result

def clear_match(notice, profile):
    """True when the notice names an audience (course/semester/institution) that includes this
    student, even if some details still need checking. Used to alert on notices flagged
    "verify" without alerting everyone about notices whose audience is unknown."""
    if relevance(notice, profile) == NOT_MATCHED or notice.processing_status != "done":
        return False
    return any(_row_matches(r, profile) for r in notice.applicability)