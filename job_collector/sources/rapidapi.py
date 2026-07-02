from __future__ import annotations

import csv
import json
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from job_collector.config import env_int
from job_collector.filters import evaluate_job, infer_employment_type, infer_work_mode
from job_collector.models import JobPosting
from job_collector.utils import first_nonempty, flatten_text, normalize_space, parse_datetime, strip_html

from .base import SourceAdapter


class RapidAPIAdapter(SourceAdapter):
    name = "rapidapi"

    HIGH_YIELD_QUERIES = [
        "frontend developer jobs in United States",
        "react developer jobs in United States",
        "front end developer jobs in United States",
        "ui developer jobs in United States",
        "web developer jobs in United States",
        "software developer react jobs in United States",
        "software engineer frontend jobs in United States",
        "contract react developer jobs in United States",
        "w2 frontend developer jobs in United States",
        "react engineer jobs in United States",
        "typescript developer jobs in United States",
        "javascript developer jobs in United States",
        "react native developer jobs in United States",
        "ui software engineer jobs in United States",
        "javascript engineer jobs in United States",
        "typescript engineer jobs in United States",
        "product engineer jobs in United States",
        "application developer jobs in United States",
        "web application developer jobs in United States",
        "client engineer jobs in United States",
        "frontend software engineer jobs in United States",
        "software engineer ui jobs in United States",
        "software engineer web jobs in United States",
        "software developer web jobs in United States",
        "software engineer react jobs in United States",
    ]

    SEARCH_TERMS = [
        "Frontend Developer",
        "Frontend Engineer",
        "React Developer",
        "React Engineer",
        "UI Developer",
        "UI Engineer",
        "Web Developer",
        "JavaScript Developer",
        "TypeScript Developer",
        "Software Developer React",
        "Software Engineer Frontend",
        "W2 React Developer",
        "Contract Frontend Developer",
        "UI Software Engineer",
        "JavaScript Engineer",
        "TypeScript Engineer",
        "Product Engineer",
        "Application Developer",
        "Web Application Developer",
        "Client Engineer",
        "Frontend Software Engineer",
        "Software Engineer UI",
        "Software Engineer Web",
        "Software Developer Web",
        "Software Engineer React",
        "Software Developer React",
    ]

    LOCATIONS = [
        "United States",
        "Remote",
        "New York NY",
        "San Francisco CA",
        "Los Angeles CA",
        "Seattle WA",
        "Austin TX",
        "Dallas TX",
        "Chicago IL",
        "Atlanta GA",
        "Boston MA",
        "Washington DC",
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
            "query_report_path": "jsearch_query_report.csv",
        }
        if not self._env_bool("ENABLE_RAPIDAPI", True):
            self.logger.info("Skipping RapidAPI because ENABLE_RAPIDAPI=false")
            return []
        api_key = self.context.env.get("RAPIDAPI_KEY", "").strip()
        if not api_key:
            self.logger.info("Skipping RapidAPI because RAPIDAPI_KEY is not set")
            return []

        host = self.context.env.get("RAPIDAPI_HOST", "jsearch.p.rapidapi.com").strip() or "jsearch.p.rapidapi.com"
        path = self.context.env.get("JSEARCH_API_PATH", "/search-v2").strip() or "/search-v2"
        max_queries = env_int(self.context.env, "RAPIDAPI_MAX_QUERIES", 60)
        num_pages = max(1, min(env_int(self.context.env, "RAPIDAPI_NUM_PAGES", 2), 3))
        date_posted = self._date_posted(since)
        jobs: list[JobPosting] = []
        seen: set[str] = set()
        query_rows: list[dict[str, int | str]] = []
        queries = self._queries(max_queries)
        for query in queries:
            query_raw = 0
            query_duplicates = 0
            query_kept = 0
            try:
                self.last_metrics["api_calls_consumed"] += 1
                data = self.context.http.get_json(
                    f"https://{host}{path}",
                    params={
                        "query": query,
                        "page": 1,
                        "num_pages": num_pages,
                        "country": "us",
                        "date_posted": date_posted,
                    },
                    headers={
                        "X-RapidAPI-Key": api_key,
                        "X-RapidAPI-Host": host,
                    },
                    cache_ttl_seconds=3600,
                )
            except Exception as exc:
                self.last_metrics["failed_calls"] += 1
                self.last_metrics["last_error"] = str(exc)
                self.logger.warning("RapidAPI search failed for %r: %s", query, exc)
                if self._is_429(exc) and self._env_bool("RAPIDAPI_DISABLE_ON_429", False):
                    self.logger.warning("Disabling remaining RapidAPI queries for this run after HTTP 429")
                    query_rows.append(
                        {
                            "query": query,
                            "raw_jobs_returned": 0,
                            "final_jobs_kept": 0,
                            "duplicates_removed": 0,
                            "calls_used": 1,
                        }
                    )
                    break
                continue

            for item in self._result_items(data):
                query_raw += 1
                self.last_metrics["raw_items"] += 1
                link, is_direct = self._apply_link(item)
                company = first_nonempty(item.get("employer_name"))
                title = first_nonempty(item.get("job_title"))
                location = self._location(item)
                key = self._dedupe_key(company, title, location, link)
                loose_key = self._dedupe_key(company, title, location, "")
                if not link or key in seen or loose_key in seen:
                    query_duplicates += 1
                    self.last_metrics["duplicates_removed"] += 1
                    continue
                seen.add(key)
                seen.add(loose_key)
                if is_direct:
                    self.last_metrics["direct_apply_links"] += 1
                description = strip_html(item.get("job_description"))
                employment_text = " ".join(
                    [
                        flatten_text(item.get("job_employment_type")),
                        flatten_text(item.get("job_employment_types")),
                        description[:500],
                    ]
                )
                jobs.append(
                    JobPosting(
                        company=company,
                        title=title,
                        location=location,
                        work_mode=infer_work_mode(location, description),
                        employment_type=infer_employment_type(employment_text),
                        posted_at=parse_datetime(
                            first_nonempty(
                                item.get("job_posted_at_datetime_utc"),
                                item.get("job_posted_at_timestamp"),
                                item.get("job_posted_at"),
                            )
                        ),
                        source="RapidAPI:JSearch",
                        apply_link=link,
                        description=description,
                    )
                )
                if evaluate_job(
                    jobs[-1],
                    since,
                    self.context.excluded_keywords or [],
                    self.context.target_keywords or [],
                )[0]:
                    query_kept += 1
            query_rows.append(
                {
                    "query": query,
                    "raw_jobs_returned": query_raw,
                    "final_jobs_kept": query_kept,
                    "duplicates_removed": query_duplicates,
                    "calls_used": 1,
                }
            )
        self.last_metrics["execution_time_seconds"] = round(time.perf_counter() - started, 3)
        self._write_query_report(query_rows)
        self._save_high_performing_queries(query_rows)
        return jobs[: max(limit * 3, limit)]

    def _env_bool(self, key: str, default: bool) -> bool:
        value = str(self.context.env.get(key, "")).strip().lower()
        if value in {"1", "true", "yes", "on"}:
            return True
        if value in {"0", "false", "no", "off"}:
            return False
        return default

    @staticmethod
    def _is_429(exc: Exception) -> bool:
        status_code = getattr(exc, "status_code", None)
        return status_code == 429 or "429" in str(exc)

    @staticmethod
    def _result_items(data: object) -> list[dict]:
        if not isinstance(data, dict):
            return []
        payload = data.get("data", [])
        if isinstance(payload, list):
            return [item for item in payload if isinstance(item, dict)]
        if isinstance(payload, dict):
            for key in ("jobs", "job_results", "results", "items"):
                items = payload.get(key)
                if isinstance(items, list):
                    return [item for item in items if isinstance(item, dict)]
            return [payload] if payload.get("job_title") or payload.get("employer_name") else []
        return []

    def _queries(self, max_queries: int) -> list[str]:
        queries: list[str] = []
        for query in [*self._load_high_performing_queries(), *self.HIGH_YIELD_QUERIES]:
            cleaned = normalize_space(query).lower()
            if cleaned and cleaned not in queries:
                queries.append(cleaned)
            if len(queries) >= max_queries:
                return queries
        return queries

    def _write_query_report(self, rows: list[dict[str, int | str]]) -> None:
        path = Path("jsearch_query_report.csv")
        with path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(
                handle,
                fieldnames=["query", "raw_jobs_returned", "final_jobs_kept", "duplicates_removed", "calls_used"],
            )
            writer.writeheader()
            writer.writerows(rows)

    def _load_high_performing_queries(self) -> list[str]:
        path = Path(".cache/jsearch_high_performing_queries.json")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        if not isinstance(data, list):
            return []
        return [normalize_space(str(query)).lower() for query in data if normalize_space(str(query))]

    def _save_high_performing_queries(self, rows: list[dict[str, int | str]]) -> None:
        ranked = sorted(
            rows,
            key=lambda row: (
                int(row.get("final_jobs_kept", 0) or 0) / max(int(row.get("calls_used", 1) or 1), 1),
                int(row.get("raw_jobs_returned", 0) or 0),
            ),
            reverse=True,
        )
        winners = [
            str(row["query"])
            for row in ranked
            if int(row.get("final_jobs_kept", 0) or 0) >= int(row.get("calls_used", 1) or 1)
        ]
        path = Path(".cache/jsearch_high_performing_queries.json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(winners[:20], indent=2), encoding="utf-8")

    @staticmethod
    def _apply_link(item: dict) -> tuple[str, bool]:
        options = item.get("apply_options") or item.get("job_apply_options") or []
        if isinstance(options, list):
            direct_options = [
                option.get("apply_link")
                for option in options
                if isinstance(option, dict) and option.get("is_direct") and option.get("apply_link")
            ]
            if direct_options:
                return first_nonempty(*direct_options), True
        primary = first_nonempty(item.get("job_apply_link"), item.get("job_apply_url"))
        if primary:
            return primary, not RapidAPIAdapter._looks_like_aggregator(primary)
        if isinstance(options, list):
            fallback_options = [
                option.get("apply_link")
                for option in options
                if isinstance(option, dict) and option.get("apply_link")
            ]
            if fallback_options:
                link = first_nonempty(*fallback_options)
                return link, not RapidAPIAdapter._looks_like_aggregator(link)
        link = first_nonempty(item.get("job_share_link"), item.get("job_google_link"))
        return link, False

    @staticmethod
    def _location(item: dict) -> str:
        location = first_nonempty(
            ", ".join(
                part
                for part in [
                    first_nonempty(item.get("job_city")),
                    first_nonempty(item.get("job_state")),
                    first_nonempty(item.get("job_country")),
                ]
                if part
            ),
            item.get("job_location"),
            "United States",
        )
        if str(item.get("job_is_remote", "")).lower() in {"true", "1", "yes"}:
            return "Remote, United States"
        return location

    @staticmethod
    def _dedupe_key(company: str, title: str, location: str, link: str) -> str:
        host = urlparse(link).netloc.lower() if link else ""
        parts = [company, title, location, host]
        return "|".join(normalize_space(part).lower() for part in parts)

    @staticmethod
    def _looks_like_aggregator(link: str) -> bool:
        host = urlparse(link).netloc.lower()
        return any(token in host for token in ["google.", "linkedin.", "indeed.", "ziprecruiter.", "glassdoor."])

    @staticmethod
    def _date_posted(since: datetime) -> str:
        age_hours = max((datetime.now(since.tzinfo) - since).total_seconds() / 3600, 0)
        if age_hours <= 24:
            return "today"
        if age_hours <= 72:
            return "3days"
        if age_hours <= 24 * 7:
            return "week"
        return "month"
