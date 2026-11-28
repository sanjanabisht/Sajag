# NoticeIQ pipeline (accurate extraction)

Drop-in files: `pdf_ingest.py` (new), `extract.py`, `llm.py`, `process.py`, `notify.py`. `mailer.py` is unchanged.
Delete the old `pdftext.py`. Add `structured_facts = db.Column(db.JSON)` to `Notice` and run:

    ALTER TABLE notices ADD COLUMN deadline_evidence TEXT NULL, ADD COLUMN extraction_method VARCHAR(10) NULL, ADD COLUMN structured_facts JSON NULL;
    UPDATE notices SET processing_status='pending';

(skip the first two columns if you already added them), then `flask --app run pipeline`.

How a notice is read: PDF text per page -> garble / OCR check (Hindi legacy fonts, bad font maps) ->
AI extracts facts, each with an exact quote -> every quote is checked against the page text, every date
against its own quote -> courses/semesters mapped to your vocabulary -> the summary is rejected if it
contains numbers or courses not in the verified facts. No API key: rules only, no raw-text summaries.
A notice is auto-approved only when nothing was rejected, uncertain or OCR'd; otherwise it is shown with
"check the original" and does not trigger new-notice alerts. Set ANTHROPIC_API_KEY (model defaults to claude-haiku-5-5).
