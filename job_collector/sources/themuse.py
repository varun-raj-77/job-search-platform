from __future__ import annotations

from datetime import datetime

from job_collector.filters import infer_employment_type, infer_work_mode
from job_collector.models import JobPosting
from job_collector.utils import first_nonempty, flatten_text, parse_datetime, strip_html

from .base import SourceAdapter


class TheMuseAdapter(SourceAdapter):
    name = "themuse"

    def collect(self, since: datetime, limit: int) -> list[JobPosting]:
        jobs: list[JobPosting] = []
        api_key = self.context.env.get("THE_MUSE_API_KEY", "").strip()

        for page in range(1, 11):
            params = {
                "page": page,
                "descending": "true",
                "category": "Software Engineering",
                "location": "United States",
            }
            if api_key:
                params["api_key"] = api_key

            data = self.context.http.get_json("https://www.themuse.com/api/public/jobs", params=params)
            items = data.get("results", [])
            if not items:
                break

            for item in items:
                locations = ", ".join(
                    loc.get("name", "") for loc in item.get("locations", []) if isinstance(loc, dict)
                )
                company = item.get("company") or {}
                refs = item.get("refs") or {}
                description = strip_html(item.get("contents"))
                employment_text = " ".join(
                    [
                        flatten_text(item.get("type")),
                        flatten_text(item.get("levels")),
                        description[:500],
                    ]
                )
                jobs.append(
                    JobPosting(
                        company=first_nonempty(company.get("name"), item.get("company_name")),
                        title=first_nonempty(item.get("name"), item.get("title")),
                        location=first_nonempty(locations, "United States"),
                        work_mode=infer_work_mode(locations, description),
                        employment_type=infer_employment_type(employment_text),
                        posted_at=parse_datetime(item.get("publication_date")),
                        source="The Muse",
                        apply_link=first_nonempty(refs.get("landing_page"), item.get("url")),
                        description=description,
                    )
                )

            if len(jobs) >= limit * 3:
                break

        return jobs
