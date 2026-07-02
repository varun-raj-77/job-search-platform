from __future__ import annotations

from datetime import datetime

from job_collector.filters import infer_employment_type, infer_work_mode
from job_collector.models import JobPosting
from job_collector.utils import first_nonempty, parse_datetime, strip_html

from .base import SourceAdapter


class RemotiveAdapter(SourceAdapter):
    name = "remotive"

    SEARCH_TERMS = [
        "frontend",
        "front end",
        "react",
        "javascript",
        "typescript",
        "software engineer",
        "software developer",
        "full stack react",
    ]

    def collect(self, since: datetime, limit: int) -> list[JobPosting]:
        jobs: list[JobPosting] = []
        seen_ids: set[str] = set()

        for term in self.search_terms(self.SEARCH_TERMS):
            data = self.context.http.get_json(
                "https://remotive.com/api/remote-jobs",
                params={"search": term},
            )
            for item in data.get("jobs", []):
                job_id = str(item.get("id") or item.get("url") or "")
                if job_id in seen_ids:
                    continue
                seen_ids.add(job_id)

                description = strip_html(item.get("description"))
                location = first_nonempty(item.get("candidate_required_location"), item.get("location"), "Remote")
                employment_text = " ".join(
                    [
                        str(item.get("job_type") or ""),
                        str(item.get("salary") or ""),
                        description[:500],
                    ]
                )
                jobs.append(
                    JobPosting(
                        company=first_nonempty(item.get("company_name"), item.get("company")),
                        title=first_nonempty(item.get("title")),
                        location=location,
                        work_mode=infer_work_mode(location, description),
                        employment_type=infer_employment_type(employment_text),
                        posted_at=parse_datetime(item.get("publication_date")),
                        source="Remotive",
                        apply_link=first_nonempty(item.get("url")),
                        description=description,
                    )
                )

        return jobs[: max(limit * 3, limit)]
