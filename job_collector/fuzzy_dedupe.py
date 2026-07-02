from __future__ import annotations

import re
from difflib import SequenceMatcher

from .models import JobPosting
from .utils import normalize_space

try:
    from rapidfuzz import fuzz
except Exception:  # pragma: no cover - optional dependency fallback
    fuzz = None


def normalized_company(value: str) -> str:
    text = normalize_space(value).lower()
    text = re.sub(r"\b(inc|llc|ltd|corp|corporation|company|co)\b\.?", "", text)
    return re.sub(r"[^a-z0-9]+", "", text)


def normalized_title(value: str) -> str:
    text = normalize_space(value).lower()
    text = re.sub(r"\b(i{1,3}|iv|v|vi{0,3}|1|2|3|4)\b", "", text)
    text = re.sub(r"\b(remote|hybrid|onsite|contract|w2|full time|full-time)\b", "", text)
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return normalize_space(text)


def is_fuzzy_duplicate(job: JobPosting, existing_jobs: list[JobPosting], threshold: int = 92) -> bool:
    company = normalized_company(job.company)
    title = normalized_title(job.title)
    if not company or not title:
        return False
    for existing in existing_jobs:
        if normalized_company(existing.company) != company:
            continue
        existing_title = normalized_title(existing.title)
        if not existing_title:
            continue
        if title == existing_title:
            return True
        if _ratio(title, existing_title) >= threshold:
            return True
    return False


def _ratio(left: str, right: str) -> int:
    if fuzz is not None:
        return int(fuzz.token_set_ratio(left, right))
    left_sorted = " ".join(sorted(left.split()))
    right_sorted = " ".join(sorted(right.split()))
    return int(SequenceMatcher(None, left_sorted, right_sorted).ratio() * 100)
