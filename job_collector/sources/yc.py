from __future__ import annotations

import re
from datetime import datetime, timedelta
from urllib.parse import urljoin

from job_collector.filters import infer_employment_type, infer_work_mode
from job_collector.models import JobPosting
from job_collector.utils import first_nonempty, normalize_space, now_utc, strip_html

from .base import SourceAdapter


class YCAdapter(SourceAdapter):
    name = "yc"

    JOBS_URL = "https://www.ycombinator.com/jobs"

    def collect(self, since: datetime, limit: int) -> list[JobPosting]:
        try:
            from bs4 import BeautifulSoup
        except Exception as exc:
            self.logger.warning("Skipping YC because beautifulsoup4 is unavailable: %s", exc)
            return []

        html = self.context.http.get(self.JOBS_URL, cache_ttl_seconds=900).text
        soup = BeautifulSoup(html, "html.parser")
        anchors = [
            anchor
            for anchor in soup.find_all("a", href=True)
            if "/companies/" in anchor["href"] and "/jobs/" in anchor["href"]
        ]

        jobs: list[JobPosting] = []
        seen: set[str] = set()
        for anchor in anchors:
            title = normalize_space(anchor.get_text(" "))
            apply_link = urljoin(self.JOBS_URL, anchor["href"])
            if not title or apply_link in seen:
                continue
            seen.add(apply_link)

            block_text = self._nearby_text(anchor)
            location = self._location_from_text(block_text)
            jobs.append(
                JobPosting(
                    company=first_nonempty(self._company_from_text(block_text), "YC Startup"),
                    title=title,
                    location=first_nonempty(location, "Unknown"),
                    work_mode=infer_work_mode(location, block_text),
                    employment_type=infer_employment_type(block_text),
                    posted_at=self._posted_at(block_text),
                    source="YC Work at a Startup",
                    apply_link=apply_link,
                    description=block_text,
                )
            )
        return jobs

    @staticmethod
    def _nearby_text(anchor) -> str:
        current = anchor
        for _ in range(5):
            current = current.parent
            if current is None:
                break
            text = normalize_space(current.get_text(" "))
            if any(token in text for token in ["Full-time", "Contract", "Remote", "ago", "Apply"]):
                return text
        return normalize_space(anchor.parent.get_text(" ") if anchor.parent else anchor.get_text(" "))

    @staticmethod
    def _company_from_text(text: str) -> str:
        match = re.search(r"^(.+?)\s+\([SW]\d{2}\)", text)
        if match:
            return normalize_space(match.group(1))
        parts = [normalize_space(part) for part in re.split(r"\s+•\s+", text) if normalize_space(part)]
        return parts[0] if parts else ""

    @staticmethod
    def _location_from_text(text: str) -> str:
        parts = [normalize_space(part) for part in re.split(r"\s+•\s+", text) if normalize_space(part)]
        for part in reversed(parts):
            if re.search(r"\b(US|United States|Remote|CA|NY|TX|WA|DC|CO|IL|MA|FL)\b", part):
                return part
        return ""

    @staticmethod
    def _posted_at(text: str):
        current = now_utc()
        lower = strip_html(text).lower()
        if "today" in lower or "just posted" in lower:
            return current
        if "yesterday" in lower or "1 day ago" in lower:
            return current - timedelta(days=1)
        match = re.search(r"(\d+)\s+hours?\s+ago", lower)
        if match:
            return current - timedelta(hours=int(match.group(1)))
        match = re.search(r"(\d+)\s+days?\s+ago", lower)
        if match:
            return current - timedelta(days=int(match.group(1)))
        return None
