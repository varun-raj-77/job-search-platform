from __future__ import annotations

from datetime import datetime

from job_collector.filters import infer_employment_type, infer_work_mode
from job_collector.models import JobPosting
from job_collector.utils import first_nonempty, flatten_text, parse_datetime, strip_html

from .base import SourceAdapter


class JobicyAdapter(SourceAdapter):
    name = "jobicy"

    API_URL = "https://jobicy.com/api/v2/remote-jobs"

    def collect(self, since: datetime, limit: int) -> list[JobPosting]:
        jobs: list[JobPosting] = []
        seen: set[str] = set()
        data = self.context.http.get_json(
            self.API_URL,
            params={"count": 100},
            cache_ttl_seconds=900,
        )
        for item in data.get("jobs", []):
            link = first_nonempty(item.get("url"), item.get("jobUrl"))
            if not link or link in seen:
                continue
            seen.add(link)
            description = strip_html(item.get("jobDescription"))
            location = first_nonempty(item.get("jobGeo"), item.get("jobLocation"), "Remote")
            text = " ".join(
                [
                    item.get("jobTitle") or "",
                    location,
                    flatten_text(item.get("jobIndustry")),
                    flatten_text(item.get("jobType")),
                    description[:500],
                ]
            )
            jobs.append(
                JobPosting(
                    company=first_nonempty(item.get("companyName")),
                    title=first_nonempty(item.get("jobTitle")),
                    location=location,
                    work_mode=infer_work_mode(location, text),
                    employment_type=infer_employment_type(text),
                    posted_at=parse_datetime(first_nonempty(item.get("pubDate"), item.get("publishedDate"))),
                    source="Jobicy",
                    apply_link=link,
                    description=text,
                )
            )
        return jobs
