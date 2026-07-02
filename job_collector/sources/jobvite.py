from __future__ import annotations

import json
import re
from datetime import datetime
from urllib.parse import urljoin, urlparse

from job_collector.config import env_list
from job_collector.filters import infer_employment_type, infer_work_mode, role_matches
from job_collector.models import JobPosting
from job_collector.utils import display_name_from_token, first_nonempty, flatten_text, normalize_space, parse_datetime, strip_html

from .base import SourceAdapter


JOBVITE_COMPANIES = [
    "hackerone",
    "natera",
]


class JobviteAdapter(SourceAdapter):
    name = "jobvite"

    def collect(self, since: datetime, limit: int) -> list[JobPosting]:
        companies = env_list(self.context.env, "JOBVITE_COMPANIES", JOBVITE_COMPANIES)
        jobs: list[JobPosting] = []
        for company in companies:
            base_url = f"https://jobs.jobvite.com/{company}/jobs"
            try:
                response = self.context.http.get(base_url, cache_ttl_seconds=900)
            except Exception as exc:
                self.logger.debug("Skipping Jobvite company %s: %s", company, exc)
                continue

            page_jobs = self._parse_json(company, base_url, response.text)
            if not page_jobs:
                page_jobs = self._parse_html(company, base_url, response.text)
            jobs.extend(page_jobs)
        return jobs

    def _parse_json(self, company: str, base_url: str, text: str) -> list[JobPosting]:
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return []

        items = []
        if isinstance(data, list):
            items = data
        elif isinstance(data, dict):
            for key in ("jobs", "positions", "requisitions", "data"):
                value = data.get(key)
                if isinstance(value, list):
                    items = value
                    break
        jobs = []
        for item in items:
            if not isinstance(item, dict):
                continue
            title = first_nonempty(item.get("title"), item.get("name"))
            location = first_nonempty(flatten_text(item.get("location")), item.get("city"), item.get("state"), "Unknown")
            description = " ".join([strip_html(item.get("description")), flatten_text(item)])
            text_blob = " ".join([title, location, description])
            jobs.append(
                JobPosting(
                    company=display_name_from_token(first_nonempty(item.get("company"), company)),
                    title=title,
                    location=location,
                    work_mode=infer_work_mode(location, text_blob),
                    employment_type=infer_employment_type(text_blob),
                    posted_at=parse_datetime(first_nonempty(item.get("datePosted"), item.get("postedDate"), item.get("createdAt"))),
                    source=f"Jobvite:{company}",
                    apply_link=first_nonempty(item.get("url"), item.get("applyUrl"), urljoin(base_url + "/", str(item.get("id") or ""))),
                    description=text_blob,
                )
            )
        return jobs

    def _parse_html(self, company: str, base_url: str, text: str) -> list[JobPosting]:
        try:
            from bs4 import BeautifulSoup
        except Exception:
            return []

        soup = BeautifulSoup(text, "html.parser")
        jobs: list[JobPosting] = []
        seen: set[str] = set()
        for anchor in soup.find_all("a", href=True):
            href = urljoin(base_url, anchor["href"])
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
                    source=f"Jobvite:{company}",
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
        return "jobs.jobvite.com" in lower and ("/job/" in lower or "/jobs/" in lower or "j?cj=" in lower)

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
        lower = text.lower()
        if "remote" in lower:
            return "Remote, United States"
        match = re.search(r"\b([A-Z][a-zA-Z .'-]+,\s*(?:AL|AK|AZ|AR|CA|CO|DE|FL|GA|IL|MA|MD|NC|NJ|NY|OH|PA|TX|VA|WA|WI|DC))\b", text)
        return match.group(1) if match else ""

    @staticmethod
    def _posted_at(text: str):
        for pattern in (r"\b\d{4}-\d{2}-\d{2}\b", r"\b\d{1,2}/\d{1,2}/\d{4}\b"):
            match = re.search(pattern, text)
            if match:
                return parse_datetime(match.group(0))
        return None
