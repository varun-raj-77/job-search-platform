from __future__ import annotations

from datetime import datetime
from urllib.parse import quote

from job_collector.config import env_list
from job_collector.filters import infer_employment_type, infer_work_mode
from job_collector.models import JobPosting
from job_collector.utils import display_name_from_token, first_nonempty, flatten_text, parse_datetime, strip_html

from .base import SourceAdapter


BAMBOOHR_COMPANIES = [
    "bamboohr",
    "clickup",
    "g2",
    "insightly",
    "lendingtree",
    "seatgeek",
    "tovala",
]


class BambooHRAdapter(SourceAdapter):
    name = "bamboohr"

    def collect(self, since: datetime, limit: int) -> list[JobPosting]:
        companies = env_list(self.context.env, "BAMBOOHR_COMPANIES", BAMBOOHR_COMPANIES)
        jobs: list[JobPosting] = []
        for company in companies:
            try:
                data = self.context.http.get_json(
                    f"https://{company}.bamboohr.com/careers/list",
                    cache_ttl_seconds=900,
                )
            except Exception as exc:
                self.logger.debug("Skipping BambooHR company %s: %s", company, exc)
                continue
            items = data.get("result") if isinstance(data, dict) else data
            for item in items or []:
                location = self._location(item)
                description = " ".join([strip_html(item.get("description")), flatten_text(item)])
                title = first_nonempty(item.get("jobOpeningName"), item.get("title"))
                job_id = first_nonempty(item.get("id"))
                jobs.append(
                    JobPosting(
                        company=display_name_from_token(company),
                        title=title,
                        location=first_nonempty(location, "Unknown"),
                        work_mode=infer_work_mode(location, description),
                        employment_type=infer_employment_type(description),
                        posted_at=parse_datetime(first_nonempty(item.get("postedDate"), item.get("datePosted"))),
                        source=f"BambooHR:{company}",
                        apply_link=f"https://{company}.bamboohr.com/careers/{quote(job_id)}" if job_id else "",
                        description=description,
                    )
                )
        return jobs

    @staticmethod
    def _location(item: dict) -> str:
        location = item.get("location") or {}
        if isinstance(location, str):
            return location
        return ", ".join(
            part
            for part in [
                first_nonempty(location.get("city")),
                first_nonempty(location.get("state")),
                first_nonempty(location.get("country")),
            ]
            if part
        )
