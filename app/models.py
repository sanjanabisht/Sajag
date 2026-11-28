import hashlib
from datetime import datetime, timezone

from flask_login import UserMixin
from sqlalchemy.dialects import mysql
from werkzeug.security import check_password_hash, generate_password_hash

from . import db, login_manager


def _utc_now():
    # naive UTC, which is what a MySQL DATETIME column stores
    return datetime.now(timezone.utc).replace(tzinfo=None)


def url_digest(url):
    """MySQL can't cheaply index very long URLs, so we index a SHA-256 of the URL."""
    return hashlib.sha256(url.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- notices
class Notice(db.Model):
    __tablename__ = "notices"

    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.Text, nullable=False)
    url = db.Column(db.String(1000), nullable=False)
    url_hash = db.Column(db.CHAR(64), nullable=False)
    published = db.Column(db.Date, nullable=False, index=True)
    kind = db.Column(db.String(10))        # pdf | image | page
    audience = db.Column(db.String(20), index=True)  # student | phd | recruitment | vendor
    first_seen = db.Column(db.DateTime, nullable=False, default=_utc_now)
    last_seen = db.Column(db.DateTime)

    # text extraction
    notice_text = db.Column(db.Text().with_variant(mysql.LONGTEXT(), "mysql"))
    content_hash = db.Column(db.CHAR(64))  # detects a silently replaced file

    # filled in by the LLM; all NULL until processed. deadline NULL means "none found".
    category = db.Column(db.String(30), index=True)
    summary = db.Column(db.Text)
    required_action = db.Column(db.Text)
    required_documents = db.Column(db.JSON)
    deadline = db.Column(db.Date, index=True)
    deadline_evidence = db.Column(db.Text)       # the line of the notice the date came from
    extraction_method = db.Column(db.String(10))  # text | ocr | none
    structured_facts = db.Column(db.JSON)          # every verified date, audience, action, quote
    eligibility_summary = db.Column(db.Text)
    needs_verification = db.Column(db.Boolean, nullable=False, default=False)
    verification_notes = db.Column(db.Text)

    # pipeline state: pending | done | failed | skipped
    processing_status = db.Column(db.String(20), nullable=False, default="pending", index=True)
    processing_error = db.Column(db.Text)
    processed_at = db.Column(db.DateTime)
    updated_at = db.Column(db.DateTime, nullable=False, default=_utc_now, onupdate=_utc_now)

    feeds = db.relationship(
        "NoticeFeed", backref="notice", cascade="all, delete-orphan"
    )
    applicability = db.relationship(
        "NoticeApplicability", backref="notice", cascade="all, delete-orphan"
    )
    eligibility = db.relationship(
        "NoticeEligibility", backref="notice", cascade="all, delete-orphan"
    )

    # The same PDF link is sometimes re-used on different dates, so the key is URL + date.
    __table_args__ = (
        db.UniqueConstraint("url_hash", "published", name="uq_notice_url_date"),
    )

    def to_dict(self):
        return {
            "id": self.id,
            "title": self.title,
            "url": self.url,
            "published": self.published.isoformat(),
            "kind": self.kind,
            "audience": self.audience,
            "feeds": [f.feed for f in self.feeds],
            "category": self.category,
            "summary": self.summary,
            "deadline": self.deadline.isoformat() if self.deadline else None,
            "needs_verification": self.needs_verification,
        }


class NoticeFeed(db.Model):
    """Which source page a notice was seen on (archive_all, live_all, live_exam)."""

    __tablename__ = "notice_feeds"

    notice_id = db.Column(
        db.Integer, db.ForeignKey("notices.id", ondelete="CASCADE"), primary_key=True
    )
    feed = db.Column(db.String(30), primary_key=True)


class NoticeApplicability(db.Model):
    """Who a notice is for. NULL in a column means "any"."""

    __tablename__ = "notice_applicability"

    id = db.Column(db.Integer, primary_key=True)
    notice_id = db.Column(
        db.Integer, db.ForeignKey("notices.id", ondelete="CASCADE"), nullable=False, index=True
    )
    institution_type = db.Column(db.String(12))
    course = db.Column(db.String(20))
    department = db.Column(db.String(80))
    semester = db.Column(db.SmallInteger)
    admission_year = db.Column(db.SmallInteger)

    __table_args__ = (
        db.CheckConstraint("semester IS NULL OR semester BETWEEN 1 AND 8",
                           name="chk_applicability_semester"),
        db.Index("idx_app_course", "course", "semester"),
    )


class NoticeEligibility(db.Model):
    """A condition beyond course/semester, e.g. a scholarship rule."""

    __tablename__ = "notice_eligibility"

    id = db.Column(db.Integer, primary_key=True)
    notice_id = db.Column(
        db.Integer, db.ForeignKey("notices.id", ondelete="CASCADE"), nullable=False, index=True
    )
    criterion_type = db.Column(db.String(30), nullable=False, index=True)
    criterion_value = db.Column(db.String(255))
    condition_text = db.Column(db.Text)
    is_mandatory = db.Column(db.Boolean, nullable=False, default=True)
    needs_manual_verification = db.Column(db.Boolean, nullable=False, default=False)


# ---------------------------------------------------------------- accounts
class User(UserMixin, db.Model):
    """Login account. Personal and academic details live in StudentProfile."""

    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(255), nullable=False, unique=True)
    password_hash = db.Column(db.String(255), nullable=False)  # never store the password
    consented_at = db.Column(db.DateTime, nullable=False, default=_utc_now)
    created_at = db.Column(db.DateTime, nullable=False, default=_utc_now)

    profile = db.relationship(
        "StudentProfile", back_populates="user", uselist=False,
        cascade="all, delete-orphan",
    )

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)


@login_manager.user_loader
def load_user(user_id):
    return db.session.get(User, int(user_id))


class StudentProfile(db.Model):
    __tablename__ = "student_profiles"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False, unique=True,
    )
    user = db.relationship("User", back_populates="profile")

    # personal
    full_name = db.Column(db.String(120), nullable=False)  # greeting in emails
    gender = db.Column(db.String(20), nullable=False)      # girls' hostel, girl-student scholarships
    # optional and sensitive: used only to match scholarship notices
    category = db.Column(db.String(10))
    family_income_band = db.Column(db.String(20))

    # academic
    institution_type = db.Column(db.String(12), nullable=False)  # utd | affiliated
    course = db.Column(db.String(20), nullable=False, index=True)
    department = db.Column(db.String(80), nullable=False)
    semester = db.Column(db.SmallInteger, index=True)  # empty for Ph.D.
    admission_year = db.Column(db.SmallInteger, nullable=False)  # batch notices, passing-out year
    roll_number = db.Column(db.String(12))  # optional
    residence = db.Column(db.String(10), nullable=False)  # hostel / bus-pass notices
    has_backlogs = db.Column(db.Boolean, nullable=False, default=False)  # re-appear notices

    # preferences
    email_reminders = db.Column(db.Boolean, nullable=False, default=True)

    created_at = db.Column(db.DateTime, nullable=False, default=_utc_now)
    updated_at = db.Column(db.DateTime, nullable=False, default=_utc_now, onupdate=_utc_now)


# ---------------------------------------------------- per-student notice activity
class UserNoticeStatus(db.Model):
    __tablename__ = "user_notice_status"

    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    notice_id = db.Column(db.Integer, db.ForeignKey("notices.id", ondelete="CASCADE"), primary_key=True)
    is_read = db.Column(db.Boolean, nullable=False, default=False)
    is_saved = db.Column(db.Boolean, nullable=False, default=False)
    is_dismissed = db.Column(db.Boolean, nullable=False, default=False)
    read_at = db.Column(db.DateTime)
    saved_at = db.Column(db.DateTime)
    updated_at = db.Column(db.DateTime, nullable=False, default=_utc_now, onupdate=_utc_now)

    __table_args__ = (db.Index("idx_status_saved", "user_id", "is_saved"),)


class NoticeFeedback(db.Model):
    """A student telling us the system got a notice wrong. Used to find and fix recurring mistakes."""
    __tablename__ = "notice_feedback"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    notice_id = db.Column(db.Integer, db.ForeignKey("notices.id", ondelete="CASCADE"), nullable=False)
    kind = db.Column(db.String(20), nullable=False)       # not_for_me | wrong_info
    comment = db.Column(db.String(500))
    created_at = db.Column(db.DateTime, nullable=False, default=_utc_now)

    notice = db.relationship("Notice")

    __table_args__ = (db.UniqueConstraint("user_id", "notice_id", "kind", name="uq_feedback"),)


class StudentTask(db.Model):
    """A deadline to act on: from a notice, or added by the student (notice_id NULL)."""

    __tablename__ = "student_tasks"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    notice_id = db.Column(db.Integer, db.ForeignKey("notices.id", ondelete="SET NULL"))
    title = db.Column(db.String(255), nullable=False)
    description = db.Column(db.Text)
    due_date = db.Column(db.Date)
    status = db.Column(db.String(20), nullable=False, default="pending", index=True)  # pending | done
    completed_at = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, nullable=False, default=_utc_now)
    updated_at = db.Column(db.DateTime, nullable=False, default=_utc_now, onupdate=_utc_now)

    __table_args__ = (
        db.UniqueConstraint("user_id", "notice_id", name="uq_task_user_notice"),
        db.Index("idx_task_user_due", "user_id", "due_date"),
    )


class Notification(db.Model):
    __tablename__ = "notifications"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    task_id = db.Column(db.Integer, db.ForeignKey("student_tasks.id", ondelete="SET NULL"))
    notice_id = db.Column(db.Integer, db.ForeignKey("notices.id", ondelete="SET NULL"))
    kind = db.Column(db.String(30), nullable=False)  # new_notice | deadline_reminder | notice_changed
    dedupe_key = db.Column(db.String(100), nullable=False)  # "task:12:1day", never send twice
    title = db.Column(db.String(255), nullable=False)
    message = db.Column(db.Text, nullable=False)
    channel = db.Column(db.String(10), nullable=False, default="email")  # email | in_app
    delivery_status = db.Column(db.String(10), nullable=False, default="pending")  # pending | sent | failed
    scheduled_at = db.Column(db.DateTime)
    sent_at = db.Column(db.DateTime)
    is_read = db.Column(db.Boolean, nullable=False, default=False)
    is_starred = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime, nullable=False, default=_utc_now)

    __table_args__ = (
        db.UniqueConstraint("user_id", "dedupe_key", name="uq_notification_dedupe"),
        db.Index("idx_notification_user", "user_id", "is_read"),
        db.Index("idx_notification_due", "delivery_status", "scheduled_at"),
    )


# ------------------------------------------------------------------ chatbot
class ChatConversation(db.Model):
    __tablename__ = "chatbot_conversations"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    title = db.Column(db.String(255))
    created_at = db.Column(db.DateTime, nullable=False, default=_utc_now)
    updated_at = db.Column(db.DateTime, nullable=False, default=_utc_now, onupdate=_utc_now)

    messages = db.relationship("ChatMessage", backref="conversation", cascade="all, delete-orphan")

    __table_args__ = (db.Index("idx_conversation_user", "user_id", "updated_at"),)


class ChatMessage(db.Model):
    __tablename__ = "chatbot_messages"

    id = db.Column(db.Integer, primary_key=True)
    conversation_id = db.Column(
        db.Integer, db.ForeignKey("chatbot_conversations.id", ondelete="CASCADE"), nullable=False
    )
    role = db.Column(db.String(10), nullable=False)  # user | assistant
    content = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=_utc_now)

    sources = db.relationship("ChatMessageSource", backref="message", cascade="all, delete-orphan")

    __table_args__ = (
        db.CheckConstraint("role IN ('user', 'assistant')", name="chk_message_role"),
        db.Index("idx_message_conversation", "conversation_id", "created_at"),
    )


class ChatMessageSource(db.Model):
    """The notices an assistant answer was based on."""

    __tablename__ = "chatbot_message_sources"

    message_id = db.Column(
        db.Integer, db.ForeignKey("chatbot_messages.id", ondelete="CASCADE"), primary_key=True
    )
    notice_id = db.Column(
        db.Integer, db.ForeignKey("notices.id", ondelete="CASCADE"), primary_key=True
    )


# ----------------------------------------------------------------- scraping
class ScrapingRun(db.Model):
    __tablename__ = "scraping_runs"

    id = db.Column(db.Integer, primary_key=True)
    feed = db.Column(db.String(30), nullable=False)
    url = db.Column(db.String(1000), nullable=False)
    started_at = db.Column(db.DateTime, nullable=False, default=_utc_now, index=True)
    finished_at = db.Column(db.DateTime)
    status = db.Column(db.String(10), nullable=False, default="running")  # running | ok | failed
    notices_found = db.Column(db.Integer, nullable=False, default=0)
    notices_added = db.Column(db.Integer, nullable=False, default=0)
    error_message = db.Column(db.Text)

# ------------------------------------------------- assistant knowledge (RAG)
class KnowledgeChunk(db.Model):
    """A passage of an official source (a notice or a portal page) the assistant can search."""

    __tablename__ = "knowledge_chunks"

    id = db.Column(db.Integer, primary_key=True)
    source_type = db.Column(db.String(10), nullable=False)  # notice | page
    notice_id = db.Column(db.BigInteger, db.ForeignKey("notices.id", ondelete="CASCADE"), index=True)
    source_url = db.Column(db.String(1000))
    title = db.Column(db.String(500), nullable=False)
    chunk_index = db.Column(db.SmallInteger, nullable=False, default=0)
    text = db.Column(db.Text().with_variant(mysql.MEDIUMTEXT(), "mysql"), nullable=False)
    content_hash = db.Column(db.CHAR(64), nullable=False)
    embedding = db.Column(db.JSON)
    published = db.Column(db.Date)
    fetched_at = db.Column(db.DateTime, nullable=False, default=_utc_now)

    __table_args__ = (db.Index("idx_chunk_source", "source_type", "source_url"),)