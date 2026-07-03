from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, ClassVar

from job_collector.brightdata_linkedin_client import (
    DATASET_ID,
    BrightDataLinkedInResult,
    submit_linkedin_jobs_snapshot,
)
from job_collector.config import env_int
from job_collector.filters import infer_employment_type, infer_work_mode
from job_collector.models import JobPosting
from job_collector.utils import first_nonempty, flatten_text, normalize_space, parse_datetime

from .base import SourceAdapter


DEFAULT_QUERIES = [
    "Frontend Developer",
    "Frontend Engineer",
    "React Developer",
    "React Engineer",
    "UI Developer",
    "UI Engineer",
    "JavaScript Developer",
    "TypeScript Developer",
    "Software Engineer Frontend",
    "Software Engineer Web",
]


class BrightDataLinkedInJobsAdapter(SourceAdapter):
    name = "brightdata_linkedin_jobs"

    _run_cache: ClassVar[dict[tuple[str, str, int], list[JobPosting]]] = {}

    def collect(self, since: datetime, limit: int) -> list[JobPosting]:
        if self.context.env.get("ENABLE_BRIGHTDATA_LINKEDIN_JOBS", "true").strip().lower() in {"0", "false", "no"}:
            self.logger.info("Bright Data LinkedIn Jobs disabled by ENABLE_BRIGHTDATA_LINKEDIN_JOBS")
            return []

        api_key = self.context.env.get("BRIGHTDATA_API_KEY", "").strip()
        if not api_key:
            self.logger.info("Bright Data LinkedIn Jobs skipped: BRIGHTDATA_API_KEY is not set")
            return []

        dataset_id = self.context.env.get("BRIGHTDATA_LINKEDIN_JOBS_DATASET_ID", DATASET_ID).strip() or DATASET_ID
        queries = self._queries()
        max_queries = max(1, env_int(self.context.env, "BRIGHTDATA_LINKEDIN_JOBS_MAX_QUERIES", len(queries)))
        queries = queries[:max_queries]
        time_range = self._time_range(since)
        cache_key = ("daily_linkedin_jobs", time_range, len(queries))
        if cache_key in self._run_cache:
            return list(self._run_cache[cache_key])

        result = self._fetch_rows(
            api_key=api_key,
            dataset_id=dataset_id,
            queries=queries,
            time_range=time_range,
        )
        jobs = self._to_jobs(result.rows)
        self.logger.info(
            "Bright Data LinkedIn snapshot_id=%s poll_duration=%ss parse_mode=%s raw_rows=%s jobs=%s status=%s",
            result.snapshot_id or "immediate",
            result.poll_duration_seconds,
            result.parse_mode,
            len(result.rows),
            len(jobs),
            result.raw_status,
        )
        self._run_cache[cache_key] = jobs
        return list(jobs)

    def _fetch_rows(
        self,
        *,
        api_key: str,
        dataset_id: str,
        queries: list[str],
        time_range: str,
    ) -> BrightDataLinkedInResult:
        request_timeout = env_int(self.context.env, "BRIGHTDATA_LINKEDIN_JOBS_TIMEOUT", 120)
        snapshot_timeout = env_int(self.context.env, "BRIGHTDATA_LINKEDIN_SNAPSHOT_TIMEOUT_SECONDS", 600)
        poll_interval = env_int(self.context.env, "BRIGHTDATA_LINKEDIN_POLL_INTERVAL_SECONDS", 15)
        self.logger.info(
            "Submitting Bright Data LinkedIn snapshot: queries=%s time_range=%s timeout=%ss poll_interval=%ss",
            len(queries),
            time_range,
            snapshot_timeout,
            poll_interval,
        )
        return submit_linkedin_jobs_snapshot(
            api_key=api_key,
            dataset_id=dataset_id,
            queries=queries,
            time_range=time_range,
            request_timeout_seconds=request_timeout,
            snapshot_timeout_seconds=snapshot_timeout,
            poll_interval_seconds=poll_interval,
        )

    def _to_jobs(self, rows: list[dict[str, Any]]) -> list[JobPosting]:
        jobs: list[JobPosting] = []
        seen: set[str] = set()
        for row in rows:
            title = first_nonempty(row.get("job_title"), row.get("title"))
            company = first_nonempty(row.get("company_name"), row.get("company"))
            linkedin_url = first_nonempty(row.get("url"), row.get("job_url"), row.get("linkedin_url"))
            apply_link = first_nonempty(row.get("apply_link"), row.get("job_apply_link"), linkedin_url)
            if not title or not company or not apply_link:
                continue
            location = first_nonempty(row.get("job_location"), row.get("location"), "United States")
            summary = flatten_text(first_nonempty(row.get("job_summary"), row.get("description"), row.get("summary")))
            employment = first_nonempty(row.get("job_employment_type"), row.get("employment_type"))
            posted_at = self._posted_at(row)
            text = " ".join([title, company, location, employment, summary])
            key = normalize_space(f"{company}|{title}|{location}|{linkedin_url or apply_link}").lower()
            if key in seen:
                continue
            seen.add(key)
            jobs.append(
                JobPosting(
                    company=company,
                    title=title,
                    location=location,
                    work_mode=infer_work_mode(location, text),
                    employment_type=infer_employment_type(f"{employment} {summary}"),
                    posted_at=posted_at,
                    source="BrightData:LinkedInJobs",
                    apply_link=apply_link,
                    description=summary,
                )
            )
        return jobs

    def _posted_at(self, row: dict[str, Any]) -> datetime | None:
        value = first_nonempty(row.get("job_posted_date"), row.get("job_posted_time"), row.get("posted_at"))
        parsed = parse_datetime(value)
        if parsed:
            return parsed
        lower = value.lower()
        now = datetime.now().astimezone()
        if "hour" in lower:
            return now - timedelta(hours=_leading_int(lower, 1))
        if "day" in lower:
            return now - timedelta(days=_leading_int(lower, 1))
        if "week" in lower:
            return now - timedelta(weeks=_leading_int(lower, 1))
        return None

    def _queries(self) -> list[str]:
        raw = self.context.env.get("BRIGHTDATA_LINKEDIN_JOBS_QUERIES", "").strip()
        if raw:
            return [item.strip() for item in raw.split(",") if item.strip()]
        return list(DEFAULT_QUERIES)

    @staticmethod
    def _time_range(since: datetime) -> str:
        age = datetime.now(tz=since.tzinfo) - since if since.tzinfo else datetime.now() - since
        if age <= timedelta(hours=30):
            return "Past 24 hours"
        if age <= timedelta(days=8):
            return "Past week"
        return "Past month"


def _leading_int(text: str, default: int) -> int:
    token = text.strip().split(" ", 1)[0]
    try:
        return int(token)
    except ValueError:
        return default
