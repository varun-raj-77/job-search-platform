from __future__ import annotations

from datetime import datetime

from job_collector.filters import infer_employment_type, infer_work_mode
from job_collector.models import JobPosting
from job_collector.utils import first_nonempty, flatten_text, parse_datetime, strip_html

from .base import SourceAdapter


class USAJobsAdapter(SourceAdapter):
    name = "usajobs"

    SEARCH_TERMS = [
        "software engineer",
        "software developer",
        "frontend developer",
        "web developer",
        "javascript developer",
    ]

    def collect(self, since: datetime, limit: int) -> list[JobPosting]:
        email = self.context.env.get("USAJOBS_EMAIL", "").strip()
        api_key = self.context.env.get("USAJOBS_API_KEY", "").strip()
        if not email or not api_key:
            self.logger.info("Skipping USAJobs because USAJOBS_EMAIL/USAJOBS_API_KEY are not set")
            return []

        days_old = max(1, (datetime.now(since.tzinfo) - since).days + 1)
        headers = {
            "Host": "data.usajobs.gov",
            "User-Agent": email,
            "Authorization-Key": api_key,
        }
        jobs: list[JobPosting] = []
        seen: set[str] = set()

        for term in self.search_terms(self.SEARCH_TERMS):
            data = self.context.http.get_json(
                "https://data.usajobs.gov/api/search",
                params={
                    "Keyword": term,
                    "LocationName": "United States",
                    "ResultsPerPage": 100,
                    "DatePosted": days_old,
                },
                headers=headers,
            )
            items = ((data.get("SearchResult") or {}).get("SearchResultItems") or [])
            for item in items:
                descriptor = item.get("MatchedObjectDescriptor") or {}
                apply_links = descriptor.get("ApplyURI") or []
                apply_link = first_nonempty(apply_links[0] if apply_links else "", descriptor.get("PositionURI"))
                if not apply_link or apply_link in seen:
                    continue
                seen.add(apply_link)

                locations = descriptor.get("PositionLocation") or []
                location = ", ".join(
                    first_nonempty(loc.get("LocationName"), loc.get("CountryCode"))
                    for loc in locations
                    if isinstance(loc, dict)
                )
                details = flatten_text(descriptor.get("UserArea")) + " " + flatten_text(descriptor.get("QualificationSummary"))
                description = strip_html(details)
                jobs.append(
                    JobPosting(
                        company=first_nonempty(descriptor.get("OrganizationName"), descriptor.get("DepartmentName")),
                        title=first_nonempty(descriptor.get("PositionTitle")),
                        location=first_nonempty(location, "United States"),
                        work_mode=infer_work_mode(location, description),
                        employment_type=infer_employment_type(description),
                        posted_at=parse_datetime(descriptor.get("PublicationStartDate")),
                        source="USAJobs",
                        apply_link=apply_link,
                        description=description,
                    )
                )

        return jobs[: max(limit * 3, limit)]
