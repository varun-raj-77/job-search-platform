from __future__ import annotations

import json
import re
from datetime import datetime
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlparse

from job_collector.filters import infer_employment_type, infer_work_mode, location_looks_us, role_matches
from job_collector.models import JobPosting
from job_collector.utils import first_nonempty, normalize_space, parse_datetime, strip_html

from .base import SourceAdapter


class JsonLdExtractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self.scripts: list[str] = []
        self._capture = False
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs):
        attrs_dict = {key.lower(): value for key, value in attrs}
        if tag.lower() == "script" and str(attrs_dict.get("type", "")).lower() == "application/ld+json":
            self._capture = True
            self._parts = []

    def handle_data(self, data: str):
        if self._capture:
            self._parts.append(data)

    def handle_endtag(self, tag: str):
        if tag.lower() == "script" and self._capture:
            self.scripts.append("".join(self._parts).strip())
            self._capture = False
            self._parts = []


class ICIMSAdapter(SourceAdapter):
    name = "icims"

    def collect(self, since: datetime, limit: int) -> list[JobPosting]:
        entries = self._entries()
        if not entries:
            self.logger.info("Skipping iCIMS because ICIMS_CAREER_PAGES is not set")
            return []

        jobs: list[JobPosting] = []
        for company, url in entries:
            try:
                html = self.context.http.get(url, cache_ttl_seconds=900).text
            except Exception as exc:
                self.logger.debug("Skipping iCIMS page %s: %s", url, exc)
                continue
            parsed = self._parse_json_ld(company, url, html)
            if parsed:
                jobs.extend(parsed)
            else:
                jobs.extend(self._parse_links(company, url, html))
        return jobs

    def _entries(self) -> list[tuple[str, str]]:
        raw = self.context.env.get("ICIMS_CAREER_PAGES", "").strip()
        entries: list[tuple[str, str]] = []
        for chunk in raw.split(";;"):
            parts = [part.strip() for part in chunk.split("|")]
            if len(parts) >= 2 and parts[0] and parts[1]:
                entries.append((parts[0], parts[1]))
        return entries

    def _parse_json_ld(self, company: str, url: str, html: str) -> list[JobPosting]:
        extractor = JsonLdExtractor()
        extractor.feed(html)
        jobs: list[JobPosting] = []
        for raw_script in extractor.scripts:
            for item in self._iter_json(raw_script):
                if not isinstance(item, dict) or item.get("@type") != "JobPosting":
                    continue
                title = first_nonempty(item.get("title"))
                location = self._location(item)
                description = strip_html(item.get("description"))
                combined = f"{title} {location} {description}"
                if not role_matches(title, combined, self.context.excluded_keywords or (), self.context.target_keywords or ()):
                    continue
                if not location_looks_us(location):
                    continue
                jobs.append(
                    JobPosting(
                        company=first_nonempty((item.get("hiringOrganization") or {}).get("name"), company),
                        title=title,
                        location=location,
                        work_mode=infer_work_mode(location, combined),
                        employment_type=infer_employment_type(combined),
                        posted_at=parse_datetime(first_nonempty(item.get("datePosted"), item.get("validThrough"))),
                        source=f"iCIMS:{company}",
                        apply_link=first_nonempty(item.get("url"), item.get("directApplyUrl"), url),
                        description=combined,
                    )
                )
        return jobs

    def _parse_links(self, company: str, url: str, html: str) -> list[JobPosting]:
        try:
            from bs4 import BeautifulSoup
        except Exception:
            return []

        soup = BeautifulSoup(html, "html.parser")
        jobs: list[JobPosting] = []
        seen: set[str] = set()
        for anchor in soup.find_all("a", href=True):
            href = urljoin(url, anchor["href"])
            if href in seen or not self._looks_like_job_url(href):
                continue
            title = normalize_space(anchor.get_text(" "))
            context_text = self._context_text(anchor)
            combined = f"{title} {context_text} {href}"
            if not role_matches(title, combined, self.context.excluded_keywords or (), self.context.target_keywords or ()):
                continue
            location = "Remote, United States" if "remote" in combined.lower() else "United States"
            seen.add(href)
            jobs.append(
                JobPosting(
                    company=company,
                    title=title,
                    location=location,
                    work_mode=infer_work_mode(location, combined),
                    employment_type=infer_employment_type(combined),
                    posted_at=None,
                    source=f"iCIMS:{company}",
                    apply_link=href,
                    description=combined,
                )
            )
        return jobs

    @staticmethod
    def _iter_json(raw_script: str):
        try:
            data = json.loads(raw_script)
        except json.JSONDecodeError:
            return
        queue: list[Any] = [data]
        while queue:
            item = queue.pop(0)
            if isinstance(item, list):
                queue.extend(item)
            elif isinstance(item, dict):
                if "@graph" in item:
                    queue.extend(item["@graph"] if isinstance(item["@graph"], list) else [item["@graph"]])
                yield item

    @staticmethod
    def _location(item: dict) -> str:
        locations = item.get("jobLocation") or item.get("applicantLocationRequirements") or []
        if isinstance(locations, dict):
            locations = [locations]
        values = []
        for location in locations if isinstance(locations, list) else []:
            address = location.get("address") if isinstance(location, dict) else None
            if isinstance(address, dict):
                values.append(
                    ", ".join(
                        part
                        for part in [
                            first_nonempty(address.get("addressLocality")),
                            first_nonempty(address.get("addressRegion")),
                            first_nonempty(address.get("addressCountry"), address.get("name")),
                        ]
                        if part
                    )
                )
        if item.get("jobLocationType") == "TELECOMMUTE":
            values.insert(0, "Remote, United States")
        return " / ".join(value for value in values if value) or "Unknown"

    @staticmethod
    def _looks_like_job_url(url: str) -> bool:
        lower = url.lower()
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"}:
            return False
        if any(blocked in lower for blocked in ["linkedin.com", "indeed.com", "google.com"]):
            return False
        return "icims.com/jobs" in lower and re.search(r"/jobs/\d+", lower) is not None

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
