from __future__ import annotations

import re
from datetime import datetime, timedelta
from urllib.parse import urljoin

from job_collector.filters import infer_employment_type, infer_work_mode
from job_collector.models import JobPosting
from job_collector.utils import first_nonempty, now_utc, parse_datetime, strip_html

from .base import SourceAdapter


class WorkdayAdapter(SourceAdapter):
    name = "workday"

    SEARCH_TERMS = [
        "frontend",
        "front end",
        "react",
        "javascript",
        "typescript",
        "software engineer",
        "software developer",
    ]

    def collect(self, since: datetime, limit: int) -> list[JobPosting]:
        sites = self._sites()
        if not sites:
            self.logger.info("Skipping Workday because WORKDAY_SITES is not set")
            return []

        jobs: list[JobPosting] = []
        seen: set[str] = set()
        for company, api_url, page_base_url in sites:
            for term in self.search_terms(self.SEARCH_TERMS):
                for offset in range(0, 80, 20):
                    data = self.context.http.post_json(
                        api_url,
                        payload={
                            "appliedFacets": {},
                            "limit": 20,
                            "offset": offset,
                            "searchText": term,
                        },
                    )
                    postings = data.get("jobPostings") or data.get("jobs") or []
                    if not postings:
                        break
                    for item in postings:
                        link = self._apply_link(item, page_base_url)
                        if not link or link in seen:
                            continue
                        seen.add(link)
                        location = first_nonempty(
                            item.get("locationsText"),
                            item.get("location"),
                            self._locations(item),
                            "Unknown",
                        )
                        posted_at = self._posted_at(
                            first_nonempty(item.get("postedOn"), item.get("startDate"), item.get("postedDate"))
                        )
                        description = strip_html(item.get("description")) + " " + str(item.get("bulletFields") or "")
                        text = " ".join([item.get("title") or "", location, description])
                        jobs.append(
                            JobPosting(
                                company=company,
                                title=first_nonempty(item.get("title")),
                                location=location,
                                work_mode=infer_work_mode(location, text),
                                employment_type=infer_employment_type(text),
                                posted_at=posted_at,
                                source=f"Workday:{company}",
                                apply_link=link,
                                description=description,
                            )
                        )
                    if len(postings) < 20:
                        break
        return jobs

    def _sites(self) -> list[tuple[str, str, str]]:
        raw = self.context.env.get("WORKDAY_SITES", "").strip()
        sites: list[tuple[str, str, str]] = []
        for chunk in raw.split(";;"):
            parts = [part.strip() for part in chunk.split("|")]
            if len(parts) >= 3 and all(parts[:3]):
                sites.append((parts[0], parts[1], parts[2].rstrip("/") + "/"))
        return sites

    @staticmethod
    def _apply_link(item: dict, page_base_url: str) -> str:
        for key in ("externalUrl", "jobUrl", "applyUrl", "url"):
            value = first_nonempty(item.get(key))
            if value:
                return value
        path = first_nonempty(item.get("externalPath"))
        return urljoin(page_base_url, path.lstrip("/")) if path else ""

    @staticmethod
    def _locations(item: dict) -> str:
        locations = item.get("locations") or []
        values = []
        for loc in locations:
            if isinstance(loc, dict):
                values.append(first_nonempty(loc.get("name"), loc.get("descriptor")))
            else:
                values.append(str(loc))
        return ", ".join(value for value in values if value)

    @staticmethod
    def _posted_at(value: str):
        parsed = parse_datetime(value)
        if parsed:
            return parsed
        text = value.lower()
        current = now_utc()
        if "today" in text or "just posted" in text:
            return current
        if "yesterday" in text:
            return current - timedelta(days=1)
        match = re.search(r"(\d+)\s+day", text)
        if match:
            return current - timedelta(days=int(match.group(1)))
        match = re.search(r"(\d+)\s+hour", text)
        if match:
            return current - timedelta(hours=int(match.group(1)))
        return None
