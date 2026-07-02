from __future__ import annotations

from datetime import datetime
from urllib.parse import quote

from job_collector.config import env_list
from job_collector.filters import infer_employment_type, infer_work_mode
from job_collector.models import JobPosting
from job_collector.utils import display_name_from_token, first_nonempty, flatten_text, parse_datetime, strip_html

from .base import SourceAdapter


RECRUITEE_COMPANIES = [
    "mollie",
    "mews",
    "rydoo",
]


class RecruiteeAdapter(SourceAdapter):
    name = "recruitee"

    def collect(self, since: datetime, limit: int) -> list[JobPosting]:
        companies = env_list(self.context.env, "RECRUITEE_COMPANIES", RECRUITEE_COMPANIES)
        jobs: list[JobPosting] = []
        for company in companies:
            try:
                data = self.context.http.get_json(
                    f"https://{quote(company)}.recruitee.com/api/offers/",
                    cache_ttl_seconds=900,
                )
            except Exception as exc:
                self.logger.debug("Skipping Recruitee company %s: %s", company, exc)
                continue

            for item in self._items(data):
                title = first_nonempty(item.get("title"), item.get("name"))
                location = first_nonempty(flatten_text(item.get("location")), flatten_text(item.get("locations")), "Unknown")
                description = " ".join(
                    [
                        strip_html(item.get("description")),
                        strip_html(item.get("requirements")),
                        flatten_text(item.get("department")),
                        flatten_text(item.get("employment_type")),
                    ]
                )
                text = " ".join([title, location, description])
                slug = first_nonempty(item.get("slug"), item.get("id"))
                jobs.append(
                    JobPosting(
                        company=display_name_from_token(first_nonempty(item.get("company_name"), company)),
                        title=title,
                        location=location,
                        work_mode=infer_work_mode(location, text),
                        employment_type=infer_employment_type(text),
                        posted_at=parse_datetime(
                            first_nonempty(item.get("published_at"), item.get("created_at"), item.get("updated_at"))
                        ),
                        source=f"Recruitee:{company}",
                        apply_link=first_nonempty(
                            item.get("careers_url"),
                            item.get("url"),
                            f"https://{quote(company)}.recruitee.com/o/{quote(slug)}" if slug else "",
                        ),
                        description=text,
                    )
                )
        return jobs

    @staticmethod
    def _items(data) -> list[dict]:
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict)]
        if not isinstance(data, dict):
            return []
        for key in ("offers", "jobs", "positions", "results"):
            value = data.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
        return []
