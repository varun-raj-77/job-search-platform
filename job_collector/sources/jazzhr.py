from __future__ import annotations

import re
from datetime import datetime
from urllib.parse import urljoin, urlparse

from job_collector.config import env_list
from job_collector.filters import infer_employment_type, infer_work_mode, role_matches
from job_collector.models import JobPosting
from job_collector.utils import display_name_from_token, first_nonempty, normalize_space, parse_datetime

from .base import SourceAdapter


JAZZHR_COMPANIES = [
    "careerminds",
    "civitaslearning",
]


class JazzHRAdapter(SourceAdapter):
    name = "jazzhr"

    def collect(self, since: datetime, limit: int) -> list[JobPosting]:
        try:
            from bs4 import BeautifulSoup
        except Exception as exc:
            self.logger.warning("Skipping JazzHR because beautifulsoup4 is unavailable: %s", exc)
            return []

        companies = env_list(self.context.env, "JAZZHR_COMPANIES", JAZZHR_COMPANIES)
        jobs: list[JobPosting] = []
        seen: set[str] = set()
        for company in companies:
            page_url = f"https://{company}.applytojob.com/apply"
            try:
                html = self.context.http.get(page_url, cache_ttl_seconds=900).text
            except Exception as exc:
                self.logger.debug("Skipping JazzHR company %s: %s", company, exc)
                continue

            soup = BeautifulSoup(html, "html.parser")
            for anchor in soup.find_all("a", href=True):
                href = urljoin(page_url, anchor["href"])
                if href in seen or not self._looks_like_job_url(href):
                    continue
                title = first_nonempty(normalize_space(anchor.get_text(" ")), self._title_from_url(href))
                context_text = self._context_text(anchor)
                combined = f"{title} {context_text} {href}"
                if not role_matches(title, combined, self.context.excluded_keywords or (), self.context.target_keywords or ()):
                    continue
                seen.add(href)
                location = first_nonempty(self._location_from_text(context_text), "United States")
                jobs.append(
                    JobPosting(
                        company=display_name_from_token(company),
                        title=title,
                        location=location,
                        work_mode=infer_work_mode(location, combined),
                        employment_type=infer_employment_type(combined),
                        posted_at=self._posted_at(context_text),
                        source=f"JazzHR:{company}",
                        apply_link=href,
                        description=combined,
                    )
                )
        return jobs

    @staticmethod
    def _looks_like_job_url(url: str) -> bool:
        lower = url.lower()
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"}:
            return False
        if any(blocked in lower for blocked in ["linkedin.com", "indeed.com", "google.com"]):
            return False
        return "applytojob.com/apply" in lower or "/apply/" in lower

    @staticmethod
    def _context_text(anchor) -> str:
        current = anchor
        for _ in range(4):
            current = current.parent
            if current is None:
                break
            text = normalize_space(current.get_text(" "))
            if len(text) > 40:
                return text
        return normalize_space(anchor.get_text(" "))

    @staticmethod
    def _title_from_url(url: str) -> str:
        slug = urlparse(url).path.rstrip("/").split("/")[-1]
        return normalize_space(re.sub(r"[-_]+", " ", slug))

    @staticmethod
    def _location_from_text(text: str) -> str:
        match = re.search(r"\b([A-Z][a-zA-Z .'-]+,\s*(?:AL|AK|AZ|AR|CA|CO|DE|FL|GA|IL|MA|MD|NC|NJ|NY|OH|PA|TX|VA|WA|WI|DC))\b", text)
        if match:
            return match.group(1)
        lower = text.lower()
        if "remote" in lower:
            return "Remote, United States"
        if "united states" in lower or "usa" in lower:
            return "United States"
        return ""

    @staticmethod
    def _posted_at(text: str):
        for pattern in (r"\b\d{4}-\d{2}-\d{2}\b", r"\b\d{1,2}/\d{1,2}/\d{4}\b"):
            match = re.search(pattern, text)
            if match:
                return parse_datetime(match.group(0))
        return None
