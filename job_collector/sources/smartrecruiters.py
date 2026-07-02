from __future__ import annotations

from datetime import datetime
from urllib.parse import quote

from job_collector.config import env_list
from job_collector.filters import infer_employment_type, infer_work_mode
from job_collector.models import JobPosting
from job_collector.utils import display_name_from_token, first_nonempty, flatten_text, parse_datetime, strip_html

from .base import SourceAdapter


SMARTRECRUITERS_COMPANIES = [
    "AveryDennison",
    "BoschGroup",
    "dentsu",
    "Experian",
    "insightglobal",
    "JobsForHumanity",
    "NielsenIQ",
    "PublicisGroupe",
    "ServiceNow",
    "SquareTrade",
    "TurnerTownsend",
    "Visa",
    "WesternDigital",
]


class SmartRecruitersAdapter(SourceAdapter):
    name = "smartrecruiters"

    def collect(self, since: datetime, limit: int) -> list[JobPosting]:
        companies = env_list(self.context.env, "SMARTRECRUITERS_COMPANIES", SMARTRECRUITERS_COMPANIES)
        jobs: list[JobPosting] = []
        for company in companies:
            try:
                data = self.context.http.get_json(
                    f"https://api.smartrecruiters.com/v1/companies/{quote(company)}/postings",
                    params={"limit": 100},
                    cache_ttl_seconds=900,
                )
            except Exception as exc:
                self.logger.debug("Skipping SmartRecruiters company %s: %s", company, exc)
                continue
            postings = data.get("content") or data.get("postings") or []
            for item in postings:
                location = self._location(item)
                description = " ".join([strip_html(item.get("jobAd")), flatten_text(item.get("customField"))])
                text = " ".join(
                    [
                        str(item.get("name") or ""),
                        location,
                        flatten_text(item.get("typeOfEmployment")),
                        description,
                    ]
                )
                job_id = first_nonempty(item.get("id"), item.get("uuid"))
                jobs.append(
                    JobPosting(
                        company=first_nonempty((item.get("company") or {}).get("name"), display_name_from_token(company)),
                        title=first_nonempty(item.get("name")),
                        location=first_nonempty(location, "Unknown"),
                        work_mode=infer_work_mode(location, text),
                        employment_type=infer_employment_type(text),
                        posted_at=parse_datetime(first_nonempty(item.get("releasedDate"), item.get("createdOn"))),
                        source=f"SmartRecruiters:{company}",
                        apply_link=first_nonempty(
                            item.get("ref"),
                            item.get("postingUrl"),
                            f"https://jobs.smartrecruiters.com/{quote(company)}/{quote(job_id)}" if job_id else "",
                        ),
                        description=text,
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
                first_nonempty(location.get("region")),
                first_nonempty(location.get("country")),
            ]
            if part
        )
