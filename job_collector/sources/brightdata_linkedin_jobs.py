from __future__ import annotations

import json
import time
from datetime import datetime, timedelta
from typing import Any, ClassVar

import requests

from job_collector.config import env_int
from job_collector.filters import infer_employment_type, infer_work_mode
from job_collector.models import JobPosting
from job_collector.utils import first_nonempty, flatten_text, normalize_space, parse_datetime

from .base import SourceAdapter


DATASET_ID = "gd_lpfll7v5hcqtkxl6l"
SCRAPE_ENDPOINT = "https://api.brightdata.com/datasets/v3/scrape"
PROGRESS_ENDPOINT = "https://api.brightdata.com/datasets/v3/progress/{snapshot_id}"
SNAPSHOT_ENDPOINT = "https://api.brightdata.com/datasets/v3/snapshot/{snapshot_id}"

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

    _run_cache: ClassVar[dict[tuple[str, int], list[JobPosting]]] = {}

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
        cache_key = ("daily_linkedin_jobs", len(queries))
        if cache_key in self._run_cache:
            return list(self._run_cache[cache_key])

        rows = self._fetch_rows(
            api_key=api_key,
            dataset_id=dataset_id,
            queries=queries,
            time_range=time_range,
        )
        jobs = self._to_jobs(rows)
        self._run_cache[cache_key] = jobs
        return list(jobs)

    def _fetch_rows(
        self,
        *,
        api_key: str,
        dataset_id: str,
        queries: list[str],
        time_range: str,
    ) -> list[dict[str, Any]]:
        timeout = env_int(self.context.env, "BRIGHTDATA_LINKEDIN_JOBS_TIMEOUT", 120)
        poll_seconds = env_int(self.context.env, "BRIGHTDATA_LINKEDIN_JOBS_POLL_SECONDS", 300)
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        payload = {
            "input": [
                {
                    "keyword": query,
                    "location": "United States",
                    "country": "US",
                    "time_range": time_range,
                    "selective_search": True,
                }
                for query in queries
            ]
        }
        response = requests.post(
            SCRAPE_ENDPOINT,
            params={
                "dataset_id": dataset_id,
                "type": "discover_new",
                "discover_by": "keyword",
                "include_errors": "true",
            },
            headers=headers,
            json=payload,
            timeout=timeout,
        )
        response.raise_for_status()
        rows, status = self._parse_records(response.text)
        if status in {"immediate_rows", "ndjson_rows"}:
            return rows

        snapshot_id = self._snapshot_id(rows)
        if not snapshot_id:
            return rows
        return self._fetch_snapshot(api_key, snapshot_id, timeout, poll_seconds)

    def _fetch_snapshot(self, api_key: str, snapshot_id: str, timeout: int, poll_seconds: int) -> list[dict[str, Any]]:
        headers = {"Authorization": f"Bearer {api_key}"}
        deadline = time.time() + poll_seconds
        last_status = "unknown"
        while time.time() < deadline:
            progress_response = requests.get(
                PROGRESS_ENDPOINT.format(snapshot_id=snapshot_id),
                headers=headers,
                timeout=timeout,
            )
            progress_response.raise_for_status()
            progress = progress_response.json()
            last_status = normalize_space(
                progress.get("status") if isinstance(progress, dict) else ""
            ).lower()
            if last_status in {"ready", "done", "completed", "success"}:
                break
            if last_status in {"failed", "error", "canceled", "cancelled"}:
                self.logger.warning("Bright Data LinkedIn snapshot failed: %s", last_status)
                return []
            time.sleep(5)
        else:
            self.logger.warning("Bright Data LinkedIn snapshot not ready after %s seconds: %s", poll_seconds, last_status)
            return []

        snapshot_response = requests.get(
            SNAPSHOT_ENDPOINT.format(snapshot_id=snapshot_id),
            params={"format": "json"},
            headers=headers,
            timeout=timeout,
        )
        snapshot_response.raise_for_status()
        rows, _status = self._parse_records(snapshot_response.text)
        return rows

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

    @staticmethod
    def _snapshot_id(rows: list[dict[str, Any]]) -> str:
        if not rows:
            return ""
        row = rows[0]
        return first_nonempty(row.get("snapshot_id"), row.get("snapshot"), row.get("id"))

    @classmethod
    def _parse_records(cls, text: str) -> tuple[list[dict[str, Any]], str]:
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            records: list[dict[str, Any]] = []
            for line in text.splitlines():
                cleaned = line.strip()
                if not cleaned:
                    continue
                try:
                    item = json.loads(cleaned)
                except json.JSONDecodeError:
                    continue
                records.extend(cls._rows_from_any(item))
            return records, "ndjson_rows" if records else "unparseable_response"

        records = cls._rows_from_any(data)
        if isinstance(data, list):
            return records, "immediate_rows"
        return records if records else ([data] if isinstance(data, dict) else []), "immediate_object"

    @classmethod
    def _rows_from_any(cls, data: Any) -> list[dict[str, Any]]:
        if isinstance(data, list):
            return [row for row in data if isinstance(row, dict)]
        if not isinstance(data, dict):
            return []
        rows = data.get("data") or data.get("results") or data.get("items")
        if isinstance(rows, list):
            return [row for row in rows if isinstance(row, dict)]
        if data.get("job_title") or data.get("company_name") or data.get("url"):
            return [data]
        return []


def _leading_int(text: str, default: int) -> int:
    token = text.strip().split(" ", 1)[0]
    try:
        return int(token)
    except ValueError:
        return default
