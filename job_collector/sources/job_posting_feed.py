from __future__ import annotations

import time
from datetime import datetime
from urllib.parse import urlparse

from job_collector.config import env_int
from job_collector.filters import infer_employment_type, infer_work_mode
from job_collector.models import JobPosting
from job_collector.sources.rapidapi import RapidAPIAdapter
from job_collector.utils import first_nonempty, flatten_text, normalize_space, parse_datetime, strip_html

from .base import SourceAdapter


class JobPostingFeedAdapter(SourceAdapter):
    name = "job_posting_feed"

    SEARCH_TERMS = RapidAPIAdapter.SEARCH_TERMS
    LOCATIONS = RapidAPIAdapter.LOCATIONS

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
        api_key = self.context.env.get("JOB_POSTING_FEED_API_KEY", "").strip()
        if not api_key:
            self.logger.info("Skipping Job Posting Feed API because JOB_POSTING_FEED_API_KEY is not set")
            return []

        host = self.context.env.get("JOB_POSTING_FEED_API_HOST", "job-posting-feed-api.p.rapidapi.com").strip()
        path = self.context.env.get("JOB_POSTING_FEED_API_PATH", "/search").strip() or "/search"
        max_queries = env_int(self.context.env, "JOB_POSTING_FEED_MAX_QUERIES", 60)
        page_limit = max(1, min(env_int(self.context.env, "JOB_POSTING_FEED_PAGE_LIMIT", 50), 100))
        date_filter = RapidAPIAdapter._date_posted(since)
        jobs: list[JobPosting] = []
        seen: set[str] = set()

        for query in self._queries(self.search_terms(self.SEARCH_TERMS), max_queries):
            try:
                self.last_metrics["api_calls_consumed"] += 1
                data = self.context.http.get_json(
                    f"https://{host}{path}",
                    params={
                        self.context.env.get("JOB_POSTING_FEED_QUERY_PARAM", "query"): query,
                        self.context.env.get("JOB_POSTING_FEED_LOCATION_PARAM", "location"): "United States",
                        self.context.env.get("JOB_POSTING_FEED_COUNTRY_PARAM", "country"): "us",
                        self.context.env.get("JOB_POSTING_FEED_DATE_PARAM", "date_posted"): date_filter,
                        self.context.env.get("JOB_POSTING_FEED_LIMIT_PARAM", "limit"): page_limit,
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
                self.logger.warning("Job Posting Feed API search failed for %r: %s", query, exc)
                continue

            for item in self._items(data):
                self.last_metrics["raw_items"] += 1
                link, is_direct = self._apply_link(item)
                company = first_nonempty(
                    item.get("company"),
                    item.get("company_name"),
                    item.get("employer_name"),
                    item.get("hiringOrganization"),
                )
                title = first_nonempty(item.get("title"), item.get("job_title"), item.get("position"))
                location = self._location(item)
                key = self._dedupe_key(company, title, location, link)
                loose_key = self._dedupe_key(company, title, location, "")
                if not link or key in seen or loose_key in seen:
                    self.last_metrics["duplicates_removed"] += 1
                    continue
                seen.add(key)
                seen.add(loose_key)
                if is_direct:
                    self.last_metrics["direct_apply_links"] += 1

                description = strip_html(
                    first_nonempty(item.get("description"), item.get("job_description"), item.get("snippet"), flatten_text(item))
                )
                employment_text = " ".join(
                    [
                        first_nonempty(item.get("employment_type"), item.get("job_employment_type"), item.get("job_type")),
                        flatten_text(item.get("employment_types")),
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
                                item.get("posted_at"),
                                item.get("posted_date"),
                                item.get("date_posted"),
                                item.get("created_at"),
                                item.get("job_posted_at_datetime_utc"),
                            )
                        ),
                        source="RapidAPI:JobPostingFeed",
                        apply_link=link,
                        description=description,
                    )
                )
        self.last_metrics["execution_time_seconds"] = round(time.perf_counter() - started, 3)
        return jobs[: max(limit * 3, limit)]

    def _queries(self, terms: list[str], max_queries: int) -> list[str]:
        queries: list[str] = []
        for term in terms:
            cleaned = normalize_space(term)
            if not cleaned:
                continue
            for location in self.LOCATIONS:
                queries.append(f"{cleaned} {location}")
                if len(queries) >= max_queries:
                    return queries
        return queries

    @staticmethod
    def _items(data) -> list[dict]:
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict)]
        if not isinstance(data, dict):
            return []
        for key in ("data", "jobs", "results", "items", "postings"):
            value = data.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
        nested = data.get("result")
        if isinstance(nested, dict):
            return JobPostingFeedAdapter._items(nested)
        return []

    @staticmethod
    def _apply_link(item: dict) -> tuple[str, bool]:
        options = item.get("apply_options") or item.get("job_apply_options") or []
        if isinstance(options, list):
            direct_options = [
                option.get("apply_link") or option.get("url")
                for option in options
                if isinstance(option, dict) and option.get("is_direct") and (option.get("apply_link") or option.get("url"))
            ]
            if direct_options:
                return first_nonempty(*direct_options), True
        link = first_nonempty(
            item.get("direct_apply_url"),
            item.get("direct_apply_link"),
            item.get("apply_url"),
            item.get("apply_link"),
            item.get("job_apply_link"),
            item.get("url"),
            item.get("job_url"),
        )
        return link, bool(link and not JobPostingFeedAdapter._looks_like_aggregator(link))

    @staticmethod
    def _location(item: dict) -> str:
        location = first_nonempty(
            item.get("location"),
            item.get("job_location"),
            ", ".join(
                part
                for part in [
                    first_nonempty(item.get("city"), item.get("job_city")),
                    first_nonempty(item.get("state"), item.get("job_state")),
                    first_nonempty(item.get("country"), item.get("job_country")),
                ]
                if part
            ),
            "United States",
        )
        if str(first_nonempty(item.get("is_remote"), item.get("job_is_remote"))).lower() in {"true", "1", "yes"}:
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
