from __future__ import annotations

import re
from datetime import datetime
from urllib.parse import urljoin, urlparse

from job_collector.filters import infer_employment_type, infer_work_mode, role_matches
from job_collector.models import JobPosting
from job_collector.utils import first_nonempty, normalize_space, parse_datetime

from .base import SourceAdapter


STAFFING_CAREER_PAGES = [
    ("Motion Recruitment", "https://motionrecruitment.com/tech-jobs"),
    ("Insight Global", "https://jobs.insightglobal.com/find_a_job/"),
    ("TEKsystems", "https://www.teksystems.com/en/careers"),
    ("Apex Systems", "https://www.apexsystems.com/jobs"),
    ("Kforce", "https://www.kforce.com/find-work/search-jobs/"),
    ("Robert Half", "https://www.roberthalf.com/us/en/jobs"),
    ("Brooksource", "https://www.brooksource.com/jobs/"),
    ("Collabera", "https://www.collabera.com/find-a-job/"),
    ("Akkodis", "https://www.akkodis.com/en-us/careers/jobs"),
    ("BCforward", "https://www.bcforward.com/careers"),
    ("Randstad Digital", "https://www.randstadusa.com/jobs/"),
    ("Experis", "https://www.experis.com/en/jobs"),
    ("Eliassen Group", "https://www.eliassen.com/job-search"),
    ("Beacon Hill Staffing", "https://beaconhillstaffing.com/jobs/"),
    ("Piper Companies", "https://www.pipercompanies.com/jobs/"),
    ("Creative Circle", "https://www.creativecircle.com/jobs/"),
    ("Genesis10", "https://www.genesis10.com/jobs/"),
    ("Judge Group", "https://www.judge.com/jobs/"),
]


class StaffingPagesAdapter(SourceAdapter):
    name = "staffing_pages"

    def collect(self, since: datetime, limit: int) -> list[JobPosting]:
        try:
            from bs4 import BeautifulSoup
        except Exception as exc:
            self.logger.warning("Skipping staffing pages because beautifulsoup4 is unavailable: %s", exc)
            return []

        jobs: list[JobPosting] = []
        seen: set[str] = set()
        for company, page_url in self._pages():
            try:
                html = self.context.http.get(page_url, cache_ttl_seconds=900).text
            except Exception as exc:
                self.logger.debug("Skipping staffing page %s: %s", page_url, exc)
                continue

            soup = BeautifulSoup(html, "html.parser")
            for anchor in soup.find_all("a", href=True):
                href = urljoin(page_url, anchor["href"])
                if href in seen or not self._looks_like_job_url(href):
                    continue
                text = normalize_space(anchor.get_text(" "))
                context_text = self._context_text(anchor)
                title = first_nonempty(text, self._title_from_url(href))
                combined = f"{title} {context_text} {href}"
                if not role_matches(
                    title,
                    combined,
                    self.context.excluded_keywords or (),
                    self.context.target_keywords or (),
                ):
                    continue
                seen.add(href)
                location = first_nonempty(self._location_from_text(context_text), "United States")
                employment_text = f"{combined} W2 contract contract-to-hire"
                jobs.append(
                    JobPosting(
                        company=company,
                        title=title,
                        location=location,
                        work_mode=infer_work_mode(location, combined),
                        employment_type=infer_employment_type(employment_text),
                        posted_at=self._posted_at(context_text),
                        source=f"StaffingPages:{company}",
                        apply_link=href,
                        description=employment_text,
                    )
                )
        return jobs

    def _pages(self) -> list[tuple[str, str]]:
        pages = list(STAFFING_CAREER_PAGES)
        raw = self.context.env.get("STAFFING_CAREER_PAGES", "").strip()
        for chunk in raw.split(";;"):
            parts = [part.strip() for part in chunk.split("|")]
            if len(parts) >= 2 and parts[0] and parts[1]:
                pages.append((parts[0], parts[1]))
        return pages

    @staticmethod
    def _looks_like_job_url(url: str) -> bool:
        parsed = urlparse(url)
        lower = url.lower()
        if parsed.scheme not in {"http", "https"}:
            return False
        if any(blocked in lower for blocked in ["linkedin.com", "indeed.com", "google.com"]):
            return False
        return any(token in lower for token in ["/job", "/jobs", "jobid", "job_id", "job-title", "careers"])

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
        match = re.search(r"\b([A-Z][a-zA-Z .'-]+,\s*(?:AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|IL|MA|MD|NC|NJ|NY|OH|PA|TX|VA|WA|WI|DC))\b", text)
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
