from __future__ import annotations

from datetime import datetime

from job_collector.filters import infer_employment_type, infer_work_mode
from job_collector.models import JobPosting
from job_collector.utils import first_nonempty, flatten_text, parse_datetime, strip_html

from .base import SourceAdapter


class RemoteOKAdapter(SourceAdapter):
    name = "remoteok"

    API_URL = "https://remoteok.com/api"

    def collect(self, since: datetime, limit: int) -> list[JobPosting]:
        data = self.context.http.get_json(self.API_URL, cache_ttl_seconds=900)
        items = data if isinstance(data, list) else []
        jobs: list[JobPosting] = []

        for item in items:
            if not isinstance(item, dict) or "legal" in item:
                continue
            tags = flatten_text(item.get("tags"))
            description = strip_html(item.get("description"))
            location = first_nonempty(item.get("location"), "Remote")
            text = " ".join([item.get("position") or "", location, tags, description[:500]])
            jobs.append(
                JobPosting(
                    company=first_nonempty(item.get("company")),
                    title=first_nonempty(item.get("position")),
                    location=location,
                    work_mode=infer_work_mode(location, text),
                    employment_type=infer_employment_type(text),
                    posted_at=parse_datetime(first_nonempty(item.get("date"), item.get("epoch"))),
                    source="RemoteOK",
                    apply_link=first_nonempty(item.get("apply_url"), item.get("url")),
                    description=text,
                )
            )
        return jobs
