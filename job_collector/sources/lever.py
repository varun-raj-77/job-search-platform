from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from urllib.parse import quote

from job_collector.config import env_list
from job_collector.filters import infer_employment_type, infer_work_mode
from job_collector.http import HttpRequestError
from job_collector.models import JobPosting
from job_collector.utils import display_name_from_token, first_nonempty, flatten_text, parse_datetime, strip_html

from .base import SourceAdapter
from .boards import LEVER_COMPANIES


class LeverAdapter(SourceAdapter):
    name = "lever"

    def collect(self, since: datetime, limit: int) -> list[JobPosting]:
        companies = env_list(self.context.env, "LEVER_COMPANIES", LEVER_COMPANIES)
        jobs: list[JobPosting] = []

        with ThreadPoolExecutor(max_workers=self.context.max_workers) as executor:
            futures = {executor.submit(self._fetch_company, company): company for company in companies}
            for future in as_completed(futures):
                company = futures[future]
                try:
                    jobs.extend(future.result())
                except HttpRequestError as exc:
                    if exc.status_code not in {404, 410}:
                        self.logger.debug("Skipping Lever company %s: %s", company, exc)
                except Exception as exc:
                    self.logger.debug("Skipping Lever company %s: %s", company, exc)

        return jobs

    def _fetch_company(self, company_token: str) -> list[JobPosting]:
        data = self.context.http.get_json(
            f"https://api.lever.co/v0/postings/{quote(company_token)}",
            params={"mode": "json"},
        )
        company = display_name_from_token(company_token)
        jobs: list[JobPosting] = []
        for item in data if isinstance(data, list) else []:
            categories = item.get("categories") or {}
            lists = item.get("lists") or {}
            location = first_nonempty(
                categories.get("location"),
                flatten_text(categories.get("allLocations")),
                flatten_text(lists.get("location")),
                "Unknown",
            )
            description = " ".join(
                [
                    strip_html(item.get("descriptionPlain")),
                    strip_html(item.get("description")),
                    strip_html(item.get("additionalPlain")),
                    flatten_text(lists),
                ]
            )
            text = " ".join(
                [
                    item.get("text") or "",
                    location,
                    categories.get("commitment") or "",
                    item.get("workplaceType") or "",
                    description[:1000],
                ]
            )
            jobs.append(
                JobPosting(
                    company=company,
                    title=first_nonempty(item.get("text")),
                    location=location,
                    work_mode=infer_work_mode(location, text),
                    employment_type=infer_employment_type(text),
                    posted_at=parse_datetime(first_nonempty(item.get("createdAt"), item.get("updatedAt"))),
                    source=f"Lever:{company_token}",
                    apply_link=first_nonempty(item.get("applyUrl"), item.get("hostedUrl")),
                    description=description,
                )
            )
        return jobs
