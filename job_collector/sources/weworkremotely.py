from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import datetime

from job_collector.filters import infer_employment_type, infer_work_mode
from job_collector.models import JobPosting
from job_collector.utils import first_nonempty, parse_datetime, strip_html

from .base import SourceAdapter


class WeWorkRemotelyAdapter(SourceAdapter):
    name = "weworkremotely"

    RSS_URL = "https://weworkremotely.com/categories/remote-programming-jobs.rss"

    def collect(self, since: datetime, limit: int) -> list[JobPosting]:
        response = self.context.http.get(self.RSS_URL, cache_ttl_seconds=900)
        root = ET.fromstring(response.text)
        jobs: list[JobPosting] = []

        for item in root.findall(".//item"):
            title_text = self._child_text(item, "title")
            company, title = self._split_title(title_text)
            description = strip_html(self._child_text(item, "description"))
            link = self._child_text(item, "link")
            location = self._location_from_text(f"{title_text} {description}")
            text = " ".join([title_text, location, description[:700]])
            jobs.append(
                JobPosting(
                    company=first_nonempty(company, "We Work Remotely Company"),
                    title=first_nonempty(title, title_text),
                    location=first_nonempty(location, "Remote"),
                    work_mode=infer_work_mode(location, text),
                    employment_type=infer_employment_type(text),
                    posted_at=parse_datetime(self._child_text(item, "pubDate")),
                    source="We Work Remotely",
                    apply_link=link,
                    description=text,
                )
            )
        return jobs

    @staticmethod
    def _child_text(item, tag: str) -> str:
        child = item.find(tag)
        return child.text.strip() if child is not None and child.text else ""

    @staticmethod
    def _split_title(value: str) -> tuple[str, str]:
        if ":" in value:
            company, title = value.split(":", 1)
            return company.strip(), title.strip()
        return "", value.strip()

    @staticmethod
    def _location_from_text(text: str) -> str:
        lower = text.lower()
        if "usa only" in lower or "us only" in lower or "united states only" in lower:
            return "Remote, United States"
        if "united states" in lower or re.search(r"\busa\b", lower):
            return "Remote, United States"
        return "Remote"
