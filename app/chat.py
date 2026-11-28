from flask import Blueprint, redirect, render_template, request, url_for
from flask_login import current_user
from flask_wtf import FlaskForm
from wtforms import StringField, SubmitField
from wtforms.validators import DataRequired, Length

from sqlalchemy import func

from . import db
from .chatbot import answer
from .models import ChatConversation, ChatMessage, ChatMessageSource, Notice
from .utils import now_utc, profile_required

bp = Blueprint("chat", __name__)


class AskForm(FlaskForm):
    question = StringField("Ask about your notices", validators=[DataRequired(), Length(max=500)],
                           render_kw={"placeholder": "e.g. What is the last date for the scholarship form?"})
    focus = StringField(render_kw={"type": "hidden"})
    submit = SubmitField("Ask")


def _current_conversation(create=False):
    conv = (ChatConversation.query.filter_by(user_id=current_user.id)
            .order_by(ChatConversation.updated_at.desc(), ChatConversation.id.desc()).first())
    if conv is None and create:
        conv = ChatConversation(user_id=current_user.id)
        db.session.add(conv)
        db.session.flush()
    return conv


@bp.route("/chat", methods=["GET", "POST"])
@profile_required
def chat():
    form = AskForm()
    focus = db.session.get(Notice, request.args.get("notice", type=int) or 0)
    if request.method == "GET" and focus:
        form.question.data = f"Explain this notice in simple language: {focus.title[:120]}"
        form.focus.data = str(focus.id)

    if form.validate_on_submit():
        focus_notice = db.session.get(Notice, int(form.focus.data)) if (form.focus.data or "").isdigit() else None
        conv = _current_conversation(create=True)
        q = form.question.data.strip()
        if conv.title is None:
            conv.title = q[:80]
        db.session.add(ChatMessage(conversation=conv, role="user", content=q))
        text, sources = answer(q, current_user.profile, focus_notice)
        reply = ChatMessage(conversation=conv, role="assistant", content=text)
        reply.sources = [ChatMessageSource(notice_id=n.id) for n in sources]
        db.session.add(reply)
        conv.updated_at = now_utc()
        db.session.commit()
        return redirect(url_for("chat.chat"))

    conv = _current_conversation()
    messages = (ChatMessage.query.filter_by(conversation_id=conv.id).order_by(ChatMessage.id).all()
                if conv else [])
    source_notices = {m.id: [db.session.get(Notice, s.notice_id) for s in m.sources]
                      for m in messages if m.role == "assistant"}
    total, oldest = db.session.query(func.count(Notice.id), func.min(Notice.published)).one()
    return render_template("chat.html", form=form, messages=messages, sources=source_notices,
                           total=total, oldest=oldest)


@bp.route("/chat/new", methods=["POST"])
@profile_required
def new_chat():
    db.session.add(ChatConversation(user_id=current_user.id))
    db.session.commit()
    return redirect(url_for("chat.chat"))
