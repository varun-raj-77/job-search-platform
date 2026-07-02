from __future__ import annotations

import re
from datetime import datetime, timedelta
from urllib.parse import urljoin

from job_collector.filters import infer_employment_type, infer_work_mode
from job_collector.models import JobPosting
from job_collector.utils import first_nonempty, normalize_space, now_utc, strip_html

from .base import SourceAdapter


class WellfoundAdapter(SourceAdapter):
    name = "wellfound"

    JOBS_URL = "https://wellfound.com/jobs"

    def collect(self, since: datetime, limit: int) -> list[JobPosting]:
        try:
            from bs4 import BeautifulSoup
        except Exception as exc:
            self.logger.warning("Skipping Wellfound because beautifulsoup4 is unavailable: %s", exc)
            return []

        html = self.context.http.get(self.JOBS_URL, cache_ttl_seconds=900).text
        soup = BeautifulSoup(html, "html.parser")
        jobs: list[JobPosting] = []
        seen: set[str] = set()

        for anchor in soup.find_all("a", href=True):
            title = normalize_space(anchor.get_text(" "))
            href = anchor["href"]
            if not title or not self._looks_like_job_link(title, href):
                continue
            apply_link = urljoin(self.JOBS_URL, href)
            if apply_link in seen:
                continue
            seen.add(apply_link)

            block_text = self._nearby_text(anchor)
            location = self._location_from_text(block_text)
            jobs.append(
                JobPosting(
                    company=first_nonempty(self._company_from_text(block_text), "Wellfound Company"),
                    title=title,
                    location=first_nonempty(location, "Unknown"),
                    work_mode=infer_work_mode(location, block_text),
                    employment_type=infer_employment_type(block_text),
                    posted_at=self._posted_at(block_text),
                    source="Wellfound",
                    apply_link=apply_link,
                    description=block_text,
                )
            )
        return jobs

    @staticmethod
    def _looks_like_job_link(title: str, href: str) -> bool:
        lower = f"{title} {href}".lower()
        if "/jobs/" not in lower and "/company/" not in lower:
            return False
        return any(
            token in lower
            for token in [
                "software",
                "frontend",
                "front-end",
                "react",
                "javascript",
                "typescript",
                "ui",
                "full stack",
                "full-stack",
            ]
        )

    @staticmethod
    def _nearby_text(anchor) -> str:
        current = anchor
        for _ in range(6):
            current = current.parent
            if current is None:
                break
            text = normalize_space(current.get_text(" "))
            lower = text.lower()
            if "remote" in lower or "today" in lower or "yesterday" in lower or "ago" in lower:
                return text
        return normalize_space(anchor.parent.get_text(" ") if anchor.parent else anchor.get_text(" "))

    @staticmethod
    def _company_from_text(text: str) -> str:
        parts = [normalize_space(part) for part in re.split(r"\s+•\s+", text) if normalize_space(part)]
        return parts[0] if len(parts) >= 2 else ""

    @staticmethod
    def _location_from_text(text: str) -> str:
        parts = [normalize_space(part) for part in re.split(r"\s+•\s+", text) if normalize_space(part)]
        matches = []
        for part in parts:
            lower = part.lower()
            if any(token in lower for token in ["remote", "united states", "new york", "san francisco", "austin", "seattle", "boston", "denver", "chicago"]):
                matches.append(part)
        return " / ".join(matches)

    @staticmethod
    def _posted_at(text: str):
        current = now_utc()
        lower = strip_html(text).lower()
        if "today" in lower:
            return current
        if "yesterday" in lower:
            return current - timedelta(days=1)
        match = re.search(r"(\d+)\s+hours?\s+ago", lower)
        if match:
            return current - timedelta(hours=int(match.group(1)))
        match = re.search(r"(\d+)\s+days?\s+ago", lower)
        if match:
            return current - timedelta(days=int(match.group(1)))
        return None
