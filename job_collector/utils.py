from __future__ import annotations

import html
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Optional

try:
    from bs4 import BeautifulSoup
except Exception:  # pragma: no cover - optional dependency fallback
    BeautifulSoup = None


TAG_RE = re.compile(r"<[^>]+>")
WHITESPACE_RE = re.compile(r"\s+")


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def normalize_space(value: Any) -> str:
    return WHITESPACE_RE.sub(" ", str(value or "")).strip()


def strip_html(value: Any) -> str:
    text = str(value or "")
    if not text:
        return ""
    if BeautifulSoup is not None:
        return normalize_space(BeautifulSoup(text, "html.parser").get_text(" "))
    return normalize_space(html.unescape(TAG_RE.sub(" ", text)))


def parse_datetime(value: Any) -> Optional[datetime]:
    if value in (None, ""):
        return None

    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, (int, float)):
        timestamp = float(value)
        if timestamp > 10_000_000_000:
            timestamp = timestamp / 1000
        dt = datetime.fromtimestamp(timestamp, timezone.utc)
    else:
        text = str(value).strip()
        if not text:
            return None

        normalized = text.replace("Z", "+00:00")
        try:
            dt = datetime.fromisoformat(normalized)
        except ValueError:
            try:
                dt = parsedate_to_datetime(text)
            except (TypeError, ValueError):
                date_only = text[:10]
                try:
                    dt = datetime.strptime(date_only, "%Y-%m-%d")
                except ValueError:
                    return None

    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def display_name_from_token(token: str) -> str:
    cleaned = re.sub(r"[-_]+", " ", token or "").strip()
    if not cleaned:
        return "Unknown"
    overrides = {
        "aws": "AWS",
        "github": "GitHub",
        "gitlab": "GitLab",
        "openai": "OpenAI",
        "okta": "Okta",
        "ui": "UI",
    }
    words = [overrides.get(part.lower(), part.capitalize()) for part in cleaned.split()]
    return " ".join(words)


def first_nonempty(*values: Any) -> str:
    for value in values:
        text = normalize_space(value)
        if text:
            return text
    return ""


def flatten_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, dict):
        return " ".join(flatten_text(v) for v in value.values())
    if isinstance(value, list):
        return " ".join(flatten_text(v) for v in value)
    return strip_html(value)
