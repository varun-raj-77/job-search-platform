from __future__ import annotations

import re
from datetime import datetime, timedelta
from html.parser import HTMLParser
from urllib.parse import urljoin

from job_collector.browser import BrowserRenderer
from job_collector.config import env_int
from job_collector.filters import infer_employment_type, infer_work_mode, location_looks_us, role_matches
from job_collector.models import JobPosting
from job_collector.utils import now_utc, parse_datetime

from .base import SourceAdapter


class LinkExtractor(HTMLParser):
    def __init__(self, base_url: str):
        super().__init__()
        self.base_url = base_url
        self.links: list[tuple[str, str]] = []
        self._current_href: str | None = None
        self._text_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs):
        if tag.lower() == "a":
            self._current_href = dict(attrs).get("href")
            self._text_parts = []

    def handle_data(self, data: str):
        if self._current_href:
            self._text_parts.append(data)

    def handle_endtag(self, tag: str):
        if tag.lower() == "a" and self._current_href:
            text = " ".join(part.strip() for part in self._text_parts if part.strip())
            if text:
                self.links.append((text, urljoin(self.base_url, self._current_href)))
            self._current_href = None
            self._text_parts = []


class CompanyPagesAdapter(SourceAdapter):
    name = "company_pages"

    def collect(self, since: datetime, limit: int) -> list[JobPosting]:
        entries = self._entries()
        if not entries:
            self.logger.info("Skipping company pages because COMPANY_CAREER_PAGES is not set")
            return []

        renderer = BrowserRenderer(
            logger=self.logger,
            enabled=self.context.env.get("ENABLE_PLAYWRIGHT_FALLBACK", "0") == "1",
            timeout_ms=env_int(self.context.env, "PLAYWRIGHT_TIMEOUT_MS", 15000),
        )
        jobs: list[JobPosting] = []
        for company, url in entries:
            html = ""
            try:
                html = self.context.http.get(url, cache_ttl_seconds=900).text
            except Exception as exc:
                self.logger.debug("Static fetch failed for %s: %s", url, exc)

            page_jobs = self._parse(company, url, html)
            if not page_jobs:
                rendered = renderer.render_html(url)
                if rendered:
                    page_jobs = self._parse(company, url, rendered)
            jobs.extend(page_jobs)
        return jobs

    def _entries(self) -> list[tuple[str, str]]:
        raw = self.context.env.get("COMPANY_CAREER_PAGES", "").strip()
        entries: list[tuple[str, str]] = []
        for chunk in raw.split(";;"):
            parts = [part.strip() for part in chunk.split("|")]
            if len(parts) >= 2 and parts[0] and parts[1]:
                entries.append((parts[0], parts[1]))
        return entries

    def _parse(self, company: str, url: str, html: str) -> list[JobPosting]:
        if not html:
            return []
        extractor = LinkExtractor(url)
        extractor.feed(html)
        jobs: list[JobPosting] = []
        for text, href in extractor.links:
            combined = f"{text} {href}"
            if not role_matches(
                text,
                combined,
                self.context.excluded_keywords or (),
                self.context.target_keywords or (),
            ):
                continue
            location = self._infer_location(combined)
            if not location_looks_us(location):
                continue
            posted_at = self._infer_posted_at(combined)
            if not posted_at:
                continue
            jobs.append(
                JobPosting(
                    company=company,
                    title=text,
                    location=location,
                    work_mode=infer_work_mode(location, combined),
                    employment_type=infer_employment_type(combined),
                    posted_at=posted_at,
                    source=f"CompanyPage:{company}",
                    apply_link=href,
                    description=combined,
                )
            )
        return jobs

    @staticmethod
    def _infer_location(text: str) -> str:
        lower = text.lower()
        if "remote" in lower and any(token in lower for token in ["us", "u.s.", "usa", "united states"]):
            return "Remote, United States"
        if "united states" in lower or "usa" in lower:
            return "United States"
        return "Unknown"

    @staticmethod
    def _infer_posted_at(text: str):
        for pattern in (r"\b\d{4}-\d{2}-\d{2}\b", r"\b\d{1,2}/\d{1,2}/\d{4}\b"):
            match = re.search(pattern, text)
            if match:
                parsed = parse_datetime(match.group(0))
                if parsed:
                    return parsed

        lower = text.lower()
        current = now_utc()
        if "today" in lower or "just posted" in lower:
            return current
        if "yesterday" in lower:
            return current - timedelta(days=1)
        match = re.search(r"\b(\d+)\s+hour", lower)
        if match:
            return current - timedelta(hours=int(match.group(1)))
        match = re.search(r"\b(\d+)\s+day", lower)
        if match:
            return current - timedelta(days=int(match.group(1)))
        return None
