from __future__ import annotations

import time
from datetime import datetime

from job_collector.config import env_int
from job_collector.filters import infer_employment_type, infer_work_mode
from job_collector.models import JobPosting
from job_collector.utils import first_nonempty, parse_datetime, strip_html

from .base import SourceAdapter


class AdzunaAdapter(SourceAdapter):
    name = "adzuna"

    SEARCH_TERMS = [
        "frontend engineer",
        "frontend developer",
        "react developer",
        "javascript developer",
        "typescript developer",
        "software engineer",
        "software developer",
        "full stack react",
    ]

    def collect(self, since: datetime, limit: int) -> list[JobPosting]:
        started = time.perf_counter()
        self.last_metrics = {
            "api_calls_consumed": 0,
            "raw_items": 0,
            "duplicates_removed": 0,
            "direct_apply_links": 0,
            "execution_time_seconds": 0.0,
            "failed_calls": 0,
            "last_error": "",
        }
        app_id = self.context.env.get("ADZUNA_APP_ID", "").strip()
        app_key = self.context.env.get("ADZUNA_APP_KEY", "").strip()
        if not app_id or not app_key:
            self.logger.info("Skipping Adzuna because ADZUNA_APP_ID/ADZUNA_APP_KEY are not set")
            return []

        max_days_old = max(1, (datetime.now(since.tzinfo) - since).days + 1)
        jobs: list[JobPosting] = []
        seen: set[str] = set()
        max_calls = env_int(self.context.env, "ADZUNA_MAX_CALLS", len(self.search_terms(self.SEARCH_TERMS)))

        for term in self.search_terms(self.SEARCH_TERMS):
            if self.last_metrics["api_calls_consumed"] >= max_calls:
                break
            try:
                self.last_metrics["api_calls_consumed"] += 1
                data = self.context.http.get_json(
                    "https://api.adzuna.com/v1/api/jobs/us/search/1",
                    params={
                        "app_id": app_id,
                        "app_key": app_key,
                        "results_per_page": 50,
                        "what": term,
                        "where": "United States",
                        "sort_by": "date",
                        "max_days_old": max_days_old,
                        "content-type": "application/json",
                    },
                )
            except Exception as exc:
                self.last_metrics["failed_calls"] += 1
                self.last_metrics["last_error"] = str(exc)
                self.logger.warning("Adzuna search failed for %r: %s", term, exc)
                continue
            for item in data.get("results", []):
                self.last_metrics["raw_items"] += 1
                link = first_nonempty(item.get("redirect_url"))
                if not link or link in seen:
                    self.last_metrics["duplicates_removed"] += 1
                    continue
                seen.add(link)
                self.last_metrics["direct_apply_links"] += 1

                company = item.get("company") or {}
                location_data = item.get("location") or {}
                location = first_nonempty(location_data.get("display_name"), "United States")
                description = strip_html(item.get("description"))
                employment_text = " ".join(
                    [
                        str(item.get("contract_time") or ""),
                        str(item.get("contract_type") or ""),
                        description[:500],
                    ]
                )
                jobs.append(
                    JobPosting(
                        company=first_nonempty(company.get("display_name"), company.get("name")),
                        title=first_nonempty(item.get("title")),
                        location=location,
                        work_mode=infer_work_mode(location, description),
                        employment_type=infer_employment_type(employment_text),
                        posted_at=parse_datetime(item.get("created")),
                        source="Adzuna",
                        apply_link=link,
                        description=description,
                    )
                )

        self.last_metrics["execution_time_seconds"] = round(time.perf_counter() - started, 3)
        return jobs[: max(limit * 3, limit)]
