from datetime import date

import pytest

from app import db, rag
from app.chatbot import answer
from app.matching import NOT_MATCHED, RELEVANT, relevance
from app.models import KnowledgeChunk
from helpers import make_notice, signup
from pipeline import knowledge


@pytest.fixture(autouse=True)
def no_ai(monkeypatch):
    """No key, no network: keyword search + plain answers, unless a test switches something on."""
    for k in ("GEMINI_API_KEY", "LLM_API_KEY", "ANTHROPIC_API_KEY", "LLM_PROVIDER", "NOTICE_LLM_PROVIDER"):
        monkeypatch.delenv(k, raising=False)
    rag._CACHE.update({"sig": None, "rows": [], "matrix": None})


def test_chunking_keeps_lines_and_overlaps():
    text = "\n".join(f"Line number {i} of the notice about the examination fee" for i in range(60))
    chunks = knowledge.chunk_text(text, size=300, overlap=80)
    assert len(chunks) > 3 and all(len(c) <= 400 for c in chunks)
    assert chunks[0].splitlines()[-1] in chunks[1]          # the overlap carries the last line forward
    assert knowledge.chunk_text("") == []


def test_language_and_intent():
    assert rag.detect_language("scholarship form ki last date kab hai") == "hinglish"
    assert rag.detect_language("छात्रवृत्ति की अंतिम तिथि क्या है") == "hi"
    assert rag.detect_language("what is the last date for the scholarship form") == "en"
    assert rag.parse_intent("latest notice")["recency"] and not rag.parse_intent("latest notice")["mine"]
    assert rag.parse_intent("latest notice related to me")["mine"]
    assert rag.parse_intent("mere liye naya notice kaunsa hai")["recency"]
    assert rag.parse_intent("मेरे लिए नया नोटिस")["mine"]
    assert not rag.parse_intent("what is the last date for the form")["recency"]   # a deadline, not recency


def test_keywords_use_the_glossary():
    assert {"scholarship", "last", "date"} <= rag.keywords("छात्रवृत्ति की अंतिम तिथि")
    assert {"exam", "examination", "date"} <= rag.keywords("pariksha ki tarikh")


def _two_notices(client):
    user = signup(client)                                    # MCA, semester 2, admitted 2025
    mine = make_notice("Date-sheet of MCA 2nd semester examinations",
                       "Date-sheet for MCA 2nd semester examinations. Last date for fee is 10-12-2026.",
                       published=date(2026, 11, 2))
    other = make_notice("Notice for B.Tech 5th semester practical examinations",
                        "Practical examinations of B.Tech 5th semester will start on 20-12-2026.",
                        published=date(2026, 11, 5))
    assert relevance(mine, user.profile) == RELEVANT and relevance(other, user.profile) == NOT_MATCHED
    return user, mine, other


def test_latest_overall_versus_latest_for_me(client):
    user, mine, other = _two_notices(client)
    text, used = answer("what is the latest notice", user.profile)
    assert "B.Tech 5th semester" in text and "MCA 2nd semester" in text    # ambiguous: both are shown
    assert [n.id for n in used] == [other.id, mine.id]
    text, used = answer("latest notice related to me", user.profile)
    assert "MCA 2nd semester" in text and "B.Tech 5th" not in text and [n.id for n in used] == [mine.id]
    text, used = answer("mere liye naya notice kaunsa hai", user.profile)
    assert "Aapke liye" in text and "MCA 2nd semester" in text
    text, used = answer("मेरे लिए नया नोटिस", user.profile)
    assert "आपके लिए" in text
    text, used = answer("latest notices of the university overall", user.profile)
    assert "B.Tech 5th" in text and "MCA 2nd" in text


def test_last_date_question_is_not_a_recency_question(client):
    user, mine, other = _two_notices(client)
    knowledge.index_notices()
    text, used = answer("what is the last date for the fee in the MCA date-sheet", user.profile)
    assert "10 Dec 2026" in text or "10-12-2026" in text and used and used[0].id == mine.id


def test_hindi_and_hinglish_questions_find_english_notices(client):
    user = signup(client)
    n = make_notice("Scholarship form for continuing students",
                    "Students must submit the scholarship form. The last date is 12-12-2026.")
    make_notice("Hostel room allotment", "Hostel rooms will be allotted on 5-12-2026 to eligible students.")
    knowledge.index_notices()
    assert KnowledgeChunk.query.filter_by(notice_id=n.id).count() >= 1
    for q in ("छात्रवृत्ति फॉर्म की अंतिम तिथि क्या है", "scholarship form ki last date kab hai"):
        text, used = answer(q, user.profile)
        assert used and used[0].id == n.id and "12-12-2026" in text and "Sources:" in text, q


def test_nothing_relevant_falls_back_to_the_original_assistant(client):
    user = signup(client)
    make_notice("Scholarship form", "Submit the scholarship form by 12-12-2026.")
    knowledge.index_notices()
    text, used = answer("zebra giraffe", user.profile)
    assert "could not find" in text and used == []


def test_reindexing_replaces_instead_of_duplicating(client):
    signup(client)
    n = make_notice("Fee notice", "Pay the examination fee online. " * 80)
    knowledge.index_notices()
    first = KnowledgeChunk.query.filter_by(notice_id=n.id).count()
    assert knowledge.index_notices() == (0, 1)                # unchanged: skipped
    n.notice_text += " New paragraph about hostel fee."
    db.session.commit()
    knowledge.index_notices()
    assert KnowledgeChunk.query.filter_by(notice_id=n.id).count() >= first
    assert KnowledgeChunk.query.filter_by(notice_id=n.id, chunk_index=0).count() == 1


def test_answer_numbers_must_come_from_the_passages():
    passages = "Last date is 12-12-2026. Fee Rs 500."
    assert rag.answer_is_supported("The last date is 12 December 2026 [1]. Fee is 500.", passages)
    assert rag.answer_is_supported("अंतिम तिथि १२-१२-२०२६ है [1]", passages)
    assert not rag.answer_is_supported("The last date is 15 December [1]", passages)


def test_ai_answer_is_used_only_when_supported(client, monkeypatch):
    from pipeline import llm
    user = signup(client)
    make_notice("Scholarship form", "Submit the scholarship form. The last date is 12-12-2026.")
    knowledge.index_notices()
    monkeypatch.setattr(llm, "llm_available", lambda: True)
    monkeypatch.setattr(llm, "ask_llm", lambda *a, **k: "Submit it by 12-12-2026 [1].")
    text, _ = answer("scholarship form last date", user.profile)
    assert text.startswith("Submit it by 12-12-2026")
    monkeypatch.setattr(llm, "ask_llm", lambda *a, **k: "Submit it by 19-12-2026 [1].")   # invented date
    text, _ = answer("scholarship form last date", user.profile)
    assert "19-12-2026" not in text.split("Sources:")[0] and "12-12-2026" in text


def test_portal_pages_are_indexed_and_cited(client, monkeypatch):
    user = signup(client)
    monkeypatch.setattr("scraper.notice_scraper.allowed_by_robots", lambda *a, **k: True)
    monkeypatch.setattr("scraper.notice_scraper.make_session", lambda c: object())
    html = ("<html><head><title>Hostel offices</title></head><body><nav>Home About</nav><main>"
            "<h1>Hostel</h1><p>Hostel admission forms are available at the hostel office on working "
            "days between 10 AM and 4 PM for all students of the university.</p></main></body></html>")
    monkeypatch.setattr(knowledge, "_fetch_page", lambda s, u: knowledge.page_text(html))
    url = "https://jcboseust.ac.in/hostel-officess"
    lines = list(knowledge.index_pages("a@b.c", delay=0, urls=[url]))
    assert any("indexed" in l for l in lines)
    assert "Home About" not in KnowledgeChunk.query.one().text          # menu text removed
    assert list(knowledge.index_pages("a@b.c", delay=0, urls=[url]))[0].startswith("[page] unchanged")
    text, used = answer("hostel admission forms kahan milte hain", user.profile)
    assert url in text and "10 AM" in text and used == []               # a page source, not a notice


def test_embedding_search_ranks_by_meaning(client, monkeypatch):
    """With (fake) embeddings, a question with no shared words still finds the right passage."""
    user = signup(client)
    vocab = {"money": 0, "fee": 0, "payment": 0, "hostel": 1, "room": 1}

    def fake_embed(texts, task="RETRIEVAL_DOCUMENT"):
        out = []
        for t in texts:
            v = [0.01, 0.01]
            for w in t.lower().split():
                if w.strip(".,?") in vocab:
                    v[vocab[w.strip(".,?")]] += 1
            n = sum(x * x for x in v) ** 0.5
            out.append([x / n for x in v])
        return out

    monkeypatch.setattr(knowledge, "embeddings_enabled", lambda: True)
    monkeypatch.setattr(knowledge, "embed_texts", fake_embed)
    a = make_notice("Fee payment notice", "Pay the fee through online payment before the due date 9-12-2026.")
    make_notice("Hostel room notice", "Hostel room allotment starts on 3-12-2026.")
    knowledge.index_notices()
    assert all(c.embedding for c in KnowledgeChunk.query.all())
    hits = rag.retrieve("how do I send money", user.profile)      # shares no word with the notice
    assert hits and hits[0][1].notice_id == a.id                    # found by meaning (fee/payment)
    hits = rag.retrieve("hostel", user.profile)
    assert hits and hits[0][1].notice_id != a.id