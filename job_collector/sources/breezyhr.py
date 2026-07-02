from __future__ import annotations

from datetime import datetime

from job_collector.config import env_list
from job_collector.filters import infer_employment_type, infer_work_mode
from job_collector.models import JobPosting
from job_collector.utils import display_name_from_token, first_nonempty, flatten_text, parse_datetime, strip_html

from .base import SourceAdapter


BREEZY_COMPANIES = [
    "air",
    "bettercloud",
    "ezcater",
    "nomadhealth",
    "virtuous",
]


class BreezyHRAdapter(SourceAdapter):
    name = "breezyhr"

    def collect(self, since: datetime, limit: int) -> list[JobPosting]:
        companies = env_list(self.context.env, "BREEZY_COMPANIES", BREEZY_COMPANIES)
        jobs: list[JobPosting] = []
        for company in companies:
            try:
                data = self.context.http.get_json(f"https://{company}.breezy.hr/json", cache_ttl_seconds=900)
            except Exception as exc:
                self.logger.debug("Skipping BreezyHR company %s: %s", company, exc)
                continue
            for item in (data if isinstance(data, list) else data.get("positions", [])):
                location = first_nonempty(item.get("location"), flatten_text(item.get("locations")), "Unknown")
                description = " ".join([strip_html(item.get("description")), flatten_text(item)])
                text = " ".join([item.get("name") or item.get("title") or "", location, description])
                jobs.append(
                    JobPosting(
                        company=display_name_from_token(company),
                        title=first_nonempty(item.get("name"), item.get("title")),
                        location=location,
                        work_mode=infer_work_mode(location, text),
                        employment_type=infer_employment_type(text),
                        posted_at=parse_datetime(first_nonempty(item.get("creation_date"), item.get("created_at"))),
                        source=f"BreezyHR:{company}",
                        apply_link=first_nonempty(item.get("url"), item.get("apply_url")),
                        description=text,
                    )
                )
        return jobs
