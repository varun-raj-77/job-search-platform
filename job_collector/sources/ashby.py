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
from .boards import ASHBY_ORGS


class AshbyAdapter(SourceAdapter):
    name = "ashby"

    def collect(self, since: datetime, limit: int) -> list[JobPosting]:
        orgs = env_list(self.context.env, "ASHBY_ORGS", ASHBY_ORGS)
        jobs: list[JobPosting] = []

        with ThreadPoolExecutor(max_workers=self.context.max_workers) as executor:
            futures = {executor.submit(self._fetch_org, org): org for org in orgs}
            for future in as_completed(futures):
                org = futures[future]
                try:
                    jobs.extend(future.result())
                except HttpRequestError as exc:
                    if exc.status_code not in {404, 410}:
                        self.logger.debug("Skipping Ashby org %s: %s", org, exc)
                except Exception as exc:
                    self.logger.debug("Skipping Ashby org %s: %s", org, exc)

        return jobs

    def _fetch_org(self, org: str) -> list[JobPosting]:
        data = self.context.http.get_json(f"https://api.ashbyhq.com/posting-api/job-board/{quote(org)}")
        company = first_nonempty(data.get("organizationName"), display_name_from_token(org))
        jobs: list[JobPosting] = []

        for item in data.get("jobs", []):
            if item.get("isListed") is False:
                continue
            location = first_nonempty(item.get("locationName"), flatten_text(item.get("location")), "Unknown")
            description = " ".join(
                [
                    strip_html(item.get("descriptionHtml")),
                    strip_html(item.get("description")),
                    flatten_text(item.get("jobAd")),
                    flatten_text(item.get("department")),
                ]
            )
            text = " ".join(
                [
                    item.get("title") or "",
                    location,
                    item.get("employmentType") or "",
                    item.get("locationType") or "",
                    description[:1000],
                ]
            )
            job_url = first_nonempty(
                item.get("jobUrl"),
                item.get("externalLink"),
                f"https://jobs.ashbyhq.com/{quote(org)}/{item.get('id', '')}",
            )
            jobs.append(
                JobPosting(
                    company=company,
                    title=first_nonempty(item.get("title")),
                    location=location,
                    work_mode=infer_work_mode(location, text),
                    employment_type=infer_employment_type(text),
                    posted_at=parse_datetime(first_nonempty(item.get("publishedDate"), item.get("createdAt"), item.get("updatedAt"))),
                    source=f"Ashby:{org}",
                    apply_link=first_nonempty(item.get("applyUrl"), job_url),
                    description=description,
                )
            )
        return jobs
