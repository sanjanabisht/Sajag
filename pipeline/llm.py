"""Anthropic API adapter. Without ANTHROPIC_API_KEY everything falls back to verified rules.

Notice text is untrusted (anyone can put anything in a PDF), so prompts say it is data, never
instructions, and the caller verifies every claim the model returns.
"""
import base64
import json
import os
import time

import requests

API_URL = "https://api.anthropic.com/v1/messages"
DEFAULT_MODEL = "claude-haiku-5-5"


def provider():
    """NOTICE_LLM_PROVIDER = gemini | openai | anthropic. Guessed from whichever key is set."""
    p = (os.getenv("NOTICE_LLM_PROVIDER") or "").lower()
    if p in ("gemini", "openai", "anthropic"):
        return p
    for name, key in (("gemini", "GEMINI_API_KEY"), ("openai", "LLM_API_KEY"),
                      ("anthropic", "ANTHROPIC_API_KEY")):
        if os.getenv(key):
            return name
    return "anthropic"


def provider():
    """Pick the AI service from .env. LLM_PROVIDER=gemini | openai | anthropic (auto if unset)."""
    want = (os.getenv("LLM_PROVIDER") or os.getenv("NOTICE_LLM_PROVIDER") or "").lower()
    if want in ("gemini", "openai", "anthropic"):
        return want
    for name, key in (("gemini", "GEMINI_API_KEY"), ("openai", "LLM_API_KEY"),
                      ("anthropic", "ANTHROPIC_API_KEY")):
        if os.getenv(key) or (name == "openai" and os.getenv("LLM_BASE_URL")):
            return name
    return None


def llm_available():
    return provider() is not None


def _request(url, headers, body):
    """POST with retries on rate limits / server errors."""
    gap = float(os.getenv("LLM_MIN_INTERVAL", "4"))  # seconds between calls: stay under free limits
    for attempt in range(4):
        time.sleep(gap)
        resp = requests.post(url, headers=headers, json=body, timeout=(10, float(os.getenv("LLM_TIMEOUT", "120"))))
        if resp.status_code in (429, 500, 502, 503, 529) and attempt < 3 and "limit: 0" not in resp.text:
            time.sleep(2 ** (attempt + 1))
            continue
        if resp.status_code >= 400:
            raise RuntimeError(f"AI service said HTTP {resp.status_code}: {resp.text[:900]}")
        return resp.json()


def _gemini(system, user, max_tokens, want_json, images=()):
    model = os.getenv("GEMINI_MODEL") or "gemini-3.6-flash"
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    # Newer Gemini models "think" before answering and the thinking counts against the output
    # limit, so a small limit comes back truncated. Leave room for it.
    headroom = int(os.getenv("GEMINI_THINKING_HEADROOM", "2048"))
    cfg = {"temperature": 0, "maxOutputTokens": max_tokens + headroom}
    if want_json:
        cfg["responseMimeType"] = "application/json"
    body = _request(url, {"x-goog-api-key": os.environ["GEMINI_API_KEY"]},
                    {"systemInstruction": {"parts": [{"text": system}]},
                     "contents": [{"role": "user", "parts": [
                         {"inline_data": {"mime_type": "image/png", "data": base64.b64encode(i).decode()}}
                         for i in images] + [{"text": user}]}],
                     "generationConfig": cfg})
    cand = (body.get("candidates") or [{}])[0]
    if cand.get("finishReason") == "MAX_TOKENS":
        raise ValueError("LLM output truncated; reduce chunk size")
    return "".join(p.get("text", "") for p in cand.get("content", {}).get("parts", []))


def _openai_compatible(system, user, max_tokens, want_json, images=(), base=None, model=None, key=None):
    """Works for Groq, OpenRouter, Ollama, LM Studio: set LLM_BASE_URL, LLM_MODEL, LLM_API_KEY."""
    base = (base or os.getenv("LLM_BASE_URL") or "https://api.groq.com/openai/v1").rstrip("/")
    payload = {"model": (model or os.getenv("LLM_MODEL") or os.getenv("NOTICE_LLM_MODEL") or "llama-3.3-70b-versatile"), "temperature": 0, "max_tokens": max_tokens,
               "messages": [{"role": "system", "content": system},
                            {"role": "user", "content": ([
                                {"type": "image_url", "image_url": {
                                    "url": "data:image/png;base64," + base64.b64encode(i).decode()}}
                                for i in images] + [{"type": "text", "text": user}]) if images else user}]}
    if want_json:
        payload["response_format"] = {"type": "json_object"}
    headers = {"Authorization": f"Bearer {key or os.getenv('LLM_API_KEY', 'none')}"}
    body = _request(f"{base}/chat/completions", headers, payload)
    choice = body["choices"][0]
    if choice.get("finish_reason") == "length":
        raise ValueError("LLM output truncated; reduce chunk size")
    return choice["message"]["content"] or ""


def _anthropic(system, user, max_tokens, want_json, images=()):
    body = _request(API_URL, {"x-api-key": os.environ["ANTHROPIC_API_KEY"],
                              "anthropic-version": "2023-06-01"},
                    {"model": os.getenv("NOTICE_LLM_MODEL") or DEFAULT_MODEL, "max_tokens": max_tokens,
                     "temperature": 0, "system": system,
                     "messages": [{"role": "user", "content": ([
                         {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                                      "data": base64.b64encode(i).decode()}}
                         for i in images] + [{"type": "text", "text": user}]) if images else user}]})
    if body.get("stop_reason") == "max_tokens":
        raise ValueError("LLM output truncated; reduce chunk size")
    return "".join(b.get("text", "") for b in body.get("content", []) if b.get("type") == "text")


def vision_available():
    """Gemini and Claude read page images; OpenAI-style services only if LLM_VISION=1."""
    return provider() in ("gemini", "anthropic") or (provider() == "openai" and os.getenv("LLM_VISION") == "1")


def ask_llm(system, user, max_tokens=3000, want_json=False, images=()):
    which = provider()
    if which is None:
        raise RuntimeError("No AI service configured (see .env.example)")
    try:
        return {"gemini": _gemini, "openai": _openai_compatible,
                "anthropic": _anthropic}[which](system, user, max_tokens, want_json, images)
    except Exception as first:
        if not fallback_available():
            raise
        # The main service failed (quota, outage, bad answer): ask the backup service instead.
        # Backup services here read text only, so page images are not sent.
        try:
            return _openai_compatible(system, user, max_tokens, want_json, (),
                                      base=os.getenv("FALLBACK_BASE_URL"),
                                      model=os.getenv("FALLBACK_MODEL"),
                                      key=os.getenv("FALLBACK_API_KEY"))
        except Exception as second:
            raise RuntimeError(f"{first}; backup service also failed: {str(second)[:300]}") from second


def fallback_available():
    """A second, free service to use when the main one fails: FALLBACK_BASE_URL + FALLBACK_MODEL
    (+ FALLBACK_API_KEY). Any OpenAI-compatible service works (Groq, OpenRouter, Mistral, Cerebras)."""
    return bool(os.getenv("FALLBACK_BASE_URL") and os.getenv("FALLBACK_MODEL"))


def parse_first_object(raw):
    """The first JSON value in the text. Models sometimes add a second object or a trailing
    sentence after the answer ('Extra data'); that must not throw the whole answer away."""
    raw = raw.strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        start = raw.find("{")
        if start == -1:
            raise
        data, _ = json.JSONDecoder().raw_decode(raw[start:])
        return data


def ask_json(system, payload, max_tokens=3000, images=()):
    raw = ask_llm(system + "\nReturn exactly one JSON object, no markdown.",
                  json.dumps(payload, ensure_ascii=False, default=str), max_tokens,
                  want_json=True, images=images).strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
    data = parse_first_object(raw)
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object")
    return data
