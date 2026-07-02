from __future__ import annotations

from datetime import datetime

from job_collector.filters import infer_employment_type, infer_work_mode
from job_collector.models import JobPosting
from job_collector.utils import first_nonempty, flatten_text, parse_datetime, strip_html

from .base import SourceAdapter


class ArbeitnowAdapter(SourceAdapter):
    name = "arbeitnow"

    def collect(self, since: datetime, limit: int) -> list[JobPosting]:
        jobs: list[JobPosting] = []
        for page in range(1, 8):
            data = self.context.http.get_json(
                "https://www.arbeitnow.com/api/job-board-api",
                params={"page": page},
            )
            items = data.get("data", [])
            if not items:
                break

            for item in items:
                description = strip_html(item.get("description"))
                location = first_nonempty(item.get("location"), "Unknown")
                employment_text = " ".join(
                    [
                        flatten_text(item.get("job_types")),
                        flatten_text(item.get("tags")),
                        description[:500],
                    ]
                )
                jobs.append(
                    JobPosting(
                        company=first_nonempty(item.get("company_name"), item.get("company")),
                        title=first_nonempty(item.get("title")),
                        location=location,
                        work_mode=infer_work_mode(location, employment_text),
                        employment_type=infer_employment_type(employment_text),
                        posted_at=parse_datetime(item.get("created_at")),
                        source="Arbeitnow",
                        apply_link=first_nonempty(item.get("url")),
                        description=description,
                    )
                )

            if len(jobs) >= limit * 3:
                break

        return jobs
