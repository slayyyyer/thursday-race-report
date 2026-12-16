#!/usr/bin/env python3
"""Shared plumbing for the two places this project calls a language model.

The censor (``llm_censor.py``) and the race reports (``report.py``) need the
same things: an API key from the environment, an OpenAI-compatible chat
endpoint, a retry for the failures that are worth retrying, and the text of
the first choice. The prompts and the post-processing stay with the feature
that owns them.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request

DEFAULT_BASE = "https://api.openai.com/v1"
DEFAULT_MODEL = "gpt-4o-mini"
TIMEOUT = 45
ATTEMPTS = 2


class Retry(Exception):
    """A failure worth trying once more (rate limit, 5xx, connection)."""


def _first(names) -> str:
    for name in names:
        value = (os.environ.get(name) or "").strip()
        if value:
            return value
    return ""


def settings(keys, bases=(), models=()) -> tuple[str, str, str] | None:
    """Return ``(key, base_url, model)``, or None when no key is configured."""
    key = _first(keys)
    if not key:
        return None
    return key, (_first(bases) or DEFAULT_BASE).rstrip("/"), _first(models) or DEFAULT_MODEL


def post(url: str, payload: dict, key: str, *, timeout: int = TIMEOUT) -> dict:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {key}",
            "User-Agent": "thursday-race-report/1.0",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code in {408, 409, 429, 500, 502, 503, 504}:
            raise Retry(f"HTTP {exc.code}") from exc
        raise
    except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
        raise Retry(str(exc)) from exc


def content(body: dict) -> str:
    """The assistant text from a chat completion."""
    try:
        choice = body["choices"][0]
        return (choice.get("message") or {}).get("content") or choice.get("text") or ""
    except (KeyError, IndexError, TypeError, AttributeError):
        raise ValueError("the answer had no completion") from None


def chat(
    url: str,
    payload: dict,
    key: str,
    *,
    attempts: int = ATTEMPTS,
    timeout: int = TIMEOUT,
    pause: float = 2,
) -> str:
    """Post the payload and return the reply text, retrying transient errors."""
    problem = "no attempt"
    for attempt in range(attempts):
        try:
            return content(post(url, payload, key, timeout=timeout))
        except Retry as exc:
            problem = str(exc)
            if attempt + 1 < attempts:
                time.sleep(pause * (attempt + 1))
    raise Retry(problem)
