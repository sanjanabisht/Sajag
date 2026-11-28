"""Accuracy tests: AI output is only kept when it is proven by the notice itself."""
from datetime import date

import pytest

from pipeline import extract as ex
from pipeline import llm
from pipeline.pdf_ingest import english_coverage, looks_garbled

PAGE = ("J.C. Bose University of Science and Technology, YMCA\n"
        "All MCA 2nd semester students must submit the re-appear form on or before 10th November, 2026\n"
        "along with fee receipt and marksheet. Late fee applies after 14.11.2026.")


def good(**kw):
    return {"category": "examination",
            "announcement": {"text": "Submit form", "source_quote": "must submit the re-appear form", "page": 1},
            "audiences": [{"course": "M.C.A.", "semester": 2, "source_quote": "All MCA 2nd semester students", "page": 1}],
            "actions": [{"actor": "student", "action": "submit form",
                         "source_quote": "must submit the re-appear form", "page": 1}],
            "deadlines": [{"date": "2026-11-10", "kind": "last_date",
                           "source_quote": "on or before 10th November, 2026", "page": 1},
                          {"date": "2026-11-14", "kind": "fee_stage_date",
                           "source_quote": "Late fee applies after 14.11.2026", "page": 1}],
            "documents": [{"name": "Marksheet", "source_quote": "fee receipt and marksheet", "page": 1}],
            "conditions": [], "consequences": [], "exceptions": [], "uncertainties": [], **kw}


@pytest.fixture
def fake_llm(monkeypatch):
    def install(extract_resp, summary=None):
        monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
        summary = summary or {"summary": "MCA 2nd semester students must submit the re-appear form by 10 Nov 2026.",
                              "required_action": "Submit form", "eligibility_summary": "MCA semester 2"}
        monkeypatch.setattr(llm, "ask_json", lambda system, payload, max_tokens=0:
                            extract_resp if "notice_text" in payload else summary)
    return install


def run(**kw):
    return ex.extract(PAGE, "Reappear", use_llm=True, pages=[PAGE], today=date(2026, 11, 8), **kw)


def test_date_must_match_its_quote_including_ordinals():
    assert ex._date_in_quote("2026-11-10", "on or before 10th November, 2026")
    assert ex._date_in_quote("2026-11-14", "after 14.11.2026")
    assert not ex._date_in_quote("2026-11-15", "after 14.11.2026")


def test_evidence_survives_line_breaks_and_case():
    assert ex._evidence_valid({"page": 1, "source_quote": "FEE RECEIPT and\nmarksheet"}, [PAGE])
    assert not ex._evidence_valid({"page": 1, "source_quote": "fee receipt and passport"}, [PAGE])
    assert not ex._evidence_valid({"page": 2, "source_quote": "fee receipt and marksheet"}, [PAGE])


def test_clean_ai_result_is_auto_approved_and_canonical(fake_llm):
    fake_llm(good())
    r = run()
    assert r["needs_verification"] is False
    assert r["applicability"] == [{"course": "MCA", "semester": 2, "department": None,
                                   "institution_type": None, "admission_year": None}]
    assert r["deadline"] == date(2026, 11, 10)  # next upcoming, not the last date
    assert "10th November" in r["deadline_evidence"]
    assert len(r["structured_facts"]["deadlines"]) == 2  # whole schedule kept


def test_invented_deadline_is_rejected_and_flagged(fake_llm):
    resp = good()
    resp["deadlines"][0]["date"] = "2026-11-20"
    fake_llm(resp)
    r = run()
    assert r["deadline"] is None and r["needs_verification"]   # the invented date is rejected; a fee-stage date is not "the deadline"


def test_semester_above_eight_rejected(fake_llm):
    resp = good()
    resp["audiences"][0]["semester"] = 10
    fake_llm(resp)
    r = run()
    assert r["applicability"] == [] and r["needs_verification"]


def test_unsupported_numbers_in_summary_are_dropped(fake_llm):
    fake_llm(good(), {"summary": "Pay Rs 5000 by 10 Nov.", "required_action": None,
                      "eligibility_summary": None})
    r = run()
    assert "5000" not in (r["summary"] or "") and r["needs_verification"]


def test_llm_crash_falls_back_to_rules(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    monkeypatch.setattr(llm, "ask_json", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")))
    r = run()
    assert r["deadline"] is None and r["needs_verification"]   # two different dates: rules do not guess
    assert "AI extraction failed" in r["verification_notes"]


def test_ocr_pages_force_verification(fake_llm):
    fake_llm(good())
    assert run(ocr_pages=[1])["needs_verification"] and run(ocr_pages=[1])["extraction_method"] == "ocr"


def test_rules_never_use_raw_text_as_summary():
    r = ex.rule_extract(PAGE, "Reappear")
    assert r["summary"] and "J.C. Bose" not in r["summary"]


def test_garbled_text_detected():
    assert looks_garbled("fo'ofo|ky; ds fo|kFkhZ ;g lwpuk gS fd d{kk dh ijh{kk")
    bad = ("J.c. Boeo unlvomlty scienee teehnology noticc studcnts semcster submlt formm bcfore datee "
           "exarnination rcsults cffective candldates reglstration admlssion departrnent ") * 2 + "the and of to"
    assert (english_coverage(bad) or 0) < 0.5  # low coverage triggers the OCR cross-check
    assert not looks_garbled(PAGE * 3)
    assert english_coverage(PAGE * 3) > 0.5


def test_gemini_and_openai_providers(monkeypatch):
    calls = []

    class R:
        status_code, text = 200, ""
        def __init__(s, j): s.j = j
        def json(s): return s.j
        def raise_for_status(s): pass

    def fake_post(url, headers=None, json=None, timeout=None):
        calls.append(url)
        if "generativelanguage" in url:
            assert "systemInstruction" in json
            return R({"candidates": [{"content": {"parts": [{"text": '{"a": 1}'}]}}]})
        return R({"choices": [{"message": {"content": '```json\n{"a": 2}\n```'}, "finish_reason": "stop"}]})

    monkeypatch.setattr(llm.requests, "post", fake_post)
    for k in ("ANTHROPIC_API_KEY", "LLM_API_KEY", "GEMINI_API_KEY", "NOTICE_LLM_PROVIDER"):
        monkeypatch.delenv(k, raising=False)
    assert not llm.llm_available()
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    assert llm.provider() == "gemini" and llm.ask_json("s", {"x": 1}) == {"a": 1}
    monkeypatch.delenv("GEMINI_API_KEY")
    monkeypatch.setenv("LLM_API_KEY", "k")
    monkeypatch.setenv("NOTICE_LLM_MODEL", "some-model")
    assert llm.ask_json("s", {"x": 1}) == {"a": 2} and "groq" in calls[-1]


def test_provider_choice(monkeypatch):
    for k in ("GEMINI_API_KEY", "LLM_API_KEY", "LLM_BASE_URL", "ANTHROPIC_API_KEY", "LLM_PROVIDER"):
        monkeypatch.delenv(k, raising=False)
    assert llm.provider() is None and not llm.llm_available()
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    assert llm.provider() == "gemini"
    monkeypatch.setenv("LLM_BASE_URL", "http://localhost:11434/v1")
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    assert llm.provider() == "openai"


def test_gemini_request_shape(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "gemini"); monkeypatch.setenv("GEMINI_API_KEY", "k")
    seen = {}

    def fake(url, headers, body):
        seen.update(url=url, body=body)
        return {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": '{"a": 1}'}]}}]}
    monkeypatch.setattr(llm, "_request", fake)
    assert llm.ask_json("sys", {"x": 1}) == {"a": 1}
    assert seen["body"]["generationConfig"]["responseMimeType"] == "application/json"


# ---------------------------------------------------------------- scanned notice, image reading
def _scanned_notice_pdf():
    """A page that is only a picture of the notice, plus a junk invisible text layer."""
    import io
    import pymupdf
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (1200, 900), "white")
    d = ImageDraw.Draw(img)
    rows = ["NOTICE  Schedule for submission of pending documents AY 2026-27",
            "1. All pending documents     30.11.2026     Nil",
            "2. All pending documents     30.12.2026     Rs. 1000/-",
            "3. Only Migration Certificate  29.01.2027   Rs. 1000/-",
            "4. Only Migration Certificate  13.02.2027   Rs. 1500/-",
            "5. Only Migration Certificate  28.02.2027   Rs. 2000/-"]
    for i, r in enumerate(rows):
        d.text((40, 60 + i * 60), r, fill="black")
    buf = io.BytesIO(); img.save(buf, "PNG")
    doc = pymupdf.open(); page = doc.new_page(width=600, height=450)
    page.insert_image(page.rect, stream=buf.getvalue())
    page.insert_text((20, 40), "fo'ofo|ky; Hkkjr ljdkj lwpuk 29.01.2027 vkns'k", fontsize=3, render_mode=3)
    return doc.tobytes()


def test_scan_is_read_from_image_and_keeps_every_date(monkeypatch):
    from pipeline.pdf_ingest import parse_pdf, render_pages
    data = _scanned_notice_pdf()
    doc = parse_pdf(data)
    imgs = render_pages(data)
    assert len(imgs) == 1 and imgs[0][:4] == b"\x89PNG"

    q = lambda t: {"source_quote": t, "page": 1}
    resp = {"category": "admission", "title_as_printed": "Schedule for submission of pending documents AY 2026-27",
            "announcement": {"text": "schedule", **q("Schedule for submission of pending documents")},
            "audiences": [{"course": None, "semester": None, "institution_type": "affiliated",
                           "description": "Students of affiliated institutes", **q("pending documents AY 2026-27")}],
            "actions": [{"actor": "institute", "action": "upload documents", **q("All pending documents 30.11.2026 Nil")}],
            "deadlines": [{"date": "2026-11-30", "kind": "last_date", "fee_inr": 0, **q("All pending documents 30.11.2026 Nil")},
                          {"date": "2026-12-30", "kind": "fee_stage_date", "fee_inr": 1000, **q("All pending documents 30.12.2026 Rs. 1000/-")},
                          {"date": "2027-02-28", "kind": "fee_stage_date", "fee_inr": 2000, **q("Only Migration Certificate 28.02.2027 Rs. 2000/-")}],
            "documents": [{"name": "Migration certificate", **q("Only Migration Certificate 28.02.2027")}],
            "conditions": [], "consequences": [], "exceptions": [], "uncertainties": []}
    seen = {}

    def fake(system, payload, max_tokens=0, images=()):
        if "notice_text" in payload:
            seen["images"] = len(images)
            return resp
        return {"summary": "Pending documents for students admitted in affiliated institutes must be uploaded "
                           "by 30 Nov 2026 with no fee, later dates carry fees up to Rs 2000.",
                "required_action": "Upload pending documents by 30 Nov 2026", "eligibility_summary": "Affiliated institutes"}
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x"); monkeypatch.setattr(llm, "ask_json", fake)
    r = ex.extract("\n".join(p.text for p in doc.pages), "Schedule", pages=[p.text for p in doc.pages],
                   warnings=doc.warnings, ocr_pages=doc.ocr_pages, today=date(2026, 11, 11), images=imgs)
    assert seen["images"] == 1                                   # the model was shown the page image
    dates = [d["date"] for d in r["structured_facts"]["deadlines"]]
    assert dates == ["2026-11-30", "2026-12-30", "2027-02-28"]   # later rows are not lost
    assert r["deadline"] == date(2026, 11, 30)                   # the NEXT upcoming date
    assert r["clean_title"].startswith("Schedule for submission")
    assert "2000" in r["summary"] and r["structured_facts"]["source"] == "ai"


def _roll_table(n=20):
    return ("NOTICE Student's name Struck-off list due to non-payment of semester fee for Odd Semester 2026\n"
            + "\n".join(f"{i} 2400100{2000 + i} 0{3 + 2 * (i % 3)} STUDENT{i} FATHER{i} B.Sc. (Maths)" for i in range(n)))


def test_student_list_notice_is_not_matched_to_whole_courses():
    r = ex.rule_extract(_roll_table(), "Struck off list")
    assert r["applicability"] == [] and r["eligibility"] == []        # no 'B.Sc' audience, no fake condition
    assert "roll number" in r["summary"] and r["needs_verification"]


def test_sc_category_not_matched_inside_bsc():
    assert ex.find_eligibility("Roll 23001323008 BHOOMI ARUN KUMAR B.SC. (BSC-M(H))") == []
    assert [e["criterion_value"] for e in ex.find_eligibility("Open to SC/ST candidates.")] == ["SC", "ST"]


def test_ai_list_notice_gets_no_audience_and_truncation_is_retried(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    text = _roll_table()
    calls = {"n": 0}

    def fake(system, payload, max_tokens=0, images=()):
        if "notice_text" in payload:
            calls["n"] += 1
            if calls["n"] == 1:
                raise ValueError("LLM output truncated; reduce chunk size")   # first answer too long
            return {"category": "academic", "is_student_list": True,
                    "announcement": {"text": "list", "source_quote": "Struck-off list due to non-payment", "page": 1},
                    "audiences": [{"course": "B.Sc", "semester": 3, "source_quote": "STUDENT1 FATHER1 B.Sc.", "page": 1}],
                    "conditions": [], "actions": [], "deadlines": [], "documents": [], "consequences": [],
                    "exceptions": [], "uncertainties": []}
        return {"summary": "List of students struck off for not paying the odd semester fee.",
                "required_action": None, "eligibility_summary": "Students named in the list"}
    monkeypatch.setattr(llm, "ask_json", fake)
    r = ex.extract(text, "Struck off", pages=[text], today=date(2026, 11, 11))
    assert calls["n"] == 2 and r["applicability"] == [] and r["needs_verification"]
    assert "struck off" in r["summary"]


def test_ai_marks_a_contractor_notice_as_not_for_students(fake_llm):
    page = "Sealed quotations are invited from approved contractors for installation of a water cooler."
    resp = {"category": "general", "audience_type": "vendors_or_staff",
            "announcement": {"text": "quotations invited", "source_quote": "Sealed quotations are invited from approved contractors", "page": 1},
            "audiences": [], "actions": [], "deadlines": [], "documents": [], "conditions": [],
            "consequences": [], "exceptions": [], "uncertainties": []}
    fake_llm(resp, {"summary": "Quotations are invited from contractors.", "required_action": None,
                    "eligibility_summary": None})
    r = ex.extract(page, "Water cooler", pages=[page], today=date(2026, 11, 13))
    assert r["audience"] == "vendor"


def test_a_general_notice_for_everyone_stays_visible(fake_llm):
    page = "The University will remain closed on 12.11.2026 on account of Diwali."
    resp = {"category": "general", "audience_type": "everyone",
            "announcement": {"text": "closed", "source_quote": "will remain closed on 12.11.2026", "page": 1},
            "audiences": [], "actions": [], "deadlines": [], "documents": [], "conditions": [],
            "consequences": [], "exceptions": [], "uncertainties": []}
    fake_llm(resp, {"summary": "Closed for Diwali.", "required_action": None, "eligibility_summary": None})
    assert ex.extract(page, "Diwali", pages=[page], today=date(2026, 11, 13))["audience"] is None


def test_ug_and_pg_audience_means_any_course_and_keeps_the_semester():
    rej = []
    rows = ex._audience_rows({"course": "all UG and PG (Regular and Reappear)", "semester": 3}, rej)
    assert rows == [{"course": None, "semester": 3, "department": None, "institution_type": None,
                     "admission_year": None}] and rej == []


def test_ug_only_expands_to_undergraduate_courses_and_respects_semester_limits():
    rows = ex._audience_rows({"course": "UG", "semester": 7}, [])
    courses = {r["course"] for r in rows}
    assert "B.Tech" in courses and "MCA" not in courses
    assert "B.Sc" not in courses and "BA" not in courses   # these stop at semester 6
    assert ex._audience_rows({"course": "Banana studies", "semester": 3}, []) == []


def test_two_deadlines_on_the_same_date_do_not_crash_the_pick():
    from datetime import date
    ds = [{"kind": "last_date", "date": "2026-12-30", "source_quote": "marks by 30.12.2026"},
          {"kind": "last_date", "date": "2026-12-30", "source_quote": "portal open till 30.12.2026"}]
    d, q = ex._pick_deadline(ds, date(2026, 11, 14))
    assert d == date(2026, 12, 30) and q
    d, q = ex._pick_deadline(ds, date(2027, 2, 1))          # both in the past
    assert d == date(2026, 12, 30)


def test_several_last_dates_use_the_next_one_that_students_must_meet():
    from datetime import date
    ds = [{"kind": "last_date", "date": "2026-11-30", "source_quote": "on or before 30.11.2026, without any late fee"},
          {"kind": "last_date", "date": "2026-12-30", "source_quote": "b"},
          {"kind": "last_date", "date": "2027-02-28", "source_quote": "c"}]
    d, q = ex._pick_deadline(ds, date(2026, 11, 15))
    assert d == date(2026, 11, 30) and "without any late fee" in q
    assert ex._pick_deadline(ds, date(2026, 12, 5))[0] == date(2026, 12, 30)      # the next one after that
    assert ex._pick_deadline(ds, date(2027, 6, 1))[0] == date(2027, 2, 28)        # all past: the latest
    assert ex._pick_deadline([{"kind": "exam_date", "date": "2026-12-30", "source_quote": "a"}],
                             date(2026, 11, 14)) == (None, None)


def test_json_with_trailing_text_or_second_object_is_still_read():
    from pipeline.llm import parse_first_object
    assert parse_first_object('{"a": 1}\n{"b": 2}') == {"a": 1}
    assert parse_first_object('Here you go: {"a": [1, 2]} Hope that helps.') == {"a": [1, 2]}
    assert parse_first_object('{"a": 1}') == {"a": 1}


T97 = ("Conduct of Practical Examinations of all UG and PG (Regular and Reappear) 3rd- 5th and 7th "
       "Semester and 1st semester (Reappeara and Regular Students) courses for Dec-2026 Exams")


def _r(course, sem, **kw):
    return {"course": course, "semester": sem, "department": None, "institution_type": None,
            "admission_year": None, **kw}


def test_title_audience_reads_level_and_semesters():
    rows = ex.title_audience(T97)
    assert {(r["course"], r["semester"]) for r in rows} == {(None, 3), (None, 5), (None, 7), (None, 1)}
    assert ex.title_audience("Exam notice for MCA 3rd semester") == [_r("MCA", 3)]
    assert ex.title_audience("Holiday on Diwali") == []
    assert ex.title_audience("Date-sheet for all UG courses (except 1st semester)") == []   # ambiguous: no claim


def test_when_the_ai_rows_miss_part_of_the_title_the_title_wins():
    ai = [_r("B.Tech", 5, institution_type="affiliated"), _r("B.Tech", 7, institution_type="affiliated")]
    rows, note = ex.reconcile_audience(T97, ai)
    assert {(r["course"], r["semester"]) for r in rows} == {(None, 3), (None, 5), (None, 7), (None, 1)}
    assert all(r["institution_type"] is None and r["admission_year"] is None for r in rows) and note


def test_when_ai_and_title_agree_the_ai_rows_are_kept():
    ai = [_r("MCA", 3, department="Computer Science and Applications")]
    rows, note = ex.reconcile_audience("Exam notice for MCA 3rd semester", ai)
    assert rows == ai and note is None
    rows, note = ex.reconcile_audience("A general notice", ai)       # title says nothing: keep the AI's rows
    assert rows == ai and note is None


def test_backup_ai_is_used_when_the_main_one_fails(monkeypatch):
    from pipeline import llm
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    monkeypatch.setenv("FALLBACK_BASE_URL", "http://backup.example/v1")
    monkeypatch.setenv("FALLBACK_MODEL", "m")
    def boom(*a, **k):
        raise RuntimeError("HTTP 429")
    monkeypatch.setattr(llm, "_gemini", boom)
    seen = {}
    def backup(system, user, max_tokens, want_json, images=(), base=None, model=None, key=None):
        seen.update(base=base, model=model, images=images)
        return '{"ok": true}'
    monkeypatch.setattr(llm, "_openai_compatible", backup)
    assert llm.ask_json("s", {"a": 1}, images=[b"png"]) == {"ok": True}
    assert seen == {"base": "http://backup.example/v1", "model": "m", "images": ()}
    monkeypatch.delenv("FALLBACK_BASE_URL")
    with pytest.raises(RuntimeError):
        llm.ask_json("s", {"a": 1})


def test_gemini_request_leaves_room_for_thinking_tokens(monkeypatch):
    from pipeline import llm
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    seen = {}
    def fake(url, headers, body):
        seen.update(body)
        return {"candidates": [{"content": {"parts": [{"text": "OK"}]}}]}
    monkeypatch.setattr(llm, "_request", fake)
    assert llm._gemini("s", "u", 20, False) == "OK"
    assert seen["generationConfig"]["maxOutputTokens"] >= 20 + 2048