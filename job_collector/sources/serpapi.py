from __future__ import annotations

import re
import time
from datetime import datetime, timedelta
from urllib.parse import urlparse

from job_collector.config import env_int
from job_collector.filters import infer_employment_type, infer_work_mode
from job_collector.models import JobPosting
from job_collector.utils import first_nonempty, flatten_text, normalize_space, now_utc, parse_datetime, strip_html

from .base import SourceAdapter


class SerpAPIAdapter(SourceAdapter):
    name = "serpapi"

    SEARCH_QUERIES = [
        "frontend developer jobs in United States",
        "react developer jobs in United States",
        "front end developer jobs in United States",
        "ui developer jobs in United States",
        "web developer jobs in United States",
        "software developer react jobs in United States",
        "software engineer frontend jobs in United States",
        "contract react developer jobs in United States",
        "w2 frontend developer jobs in United States",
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
        "software engineer frontend jobs in United States",
        "software engineer web jobs in United States",
        "software developer web jobs in United States",
        "software engineer react jobs in United States",
        "software developer react jobs in United States",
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
        api_key = self.context.env.get("SERPAPI_API_KEY", "").strip()
        if not api_key:
            self.logger.info("Skipping SerpAPI because SERPAPI_API_KEY is not set")
            return []

        max_calls = env_int(self.context.env, "SERPAPI_MAX_CALLS", 20)
        max_pages = max(1, min(env_int(self.context.env, "SERPAPI_MAX_PAGES", 2), 5))
        endpoint = self.context.env.get("SERPAPI_ENDPOINT", "https://serpapi.com/search.json").strip()
        jobs: list[JobPosting] = []
        seen: set[str] = set()

        for query in self._queries(max_calls):
            next_page_token = ""
            for page_number in range(max_pages):
                if self.last_metrics["api_calls_consumed"] >= max_calls:
                    self.last_metrics["execution_time_seconds"] = round(time.perf_counter() - started, 3)
                    return jobs[: max(limit * 3, limit)]
                params = {
                    "engine": "google_jobs",
                    "q": query,
                    "location": "United States",
                    "gl": "us",
                    "hl": "en",
                    "api_key": api_key,
                }
                if next_page_token:
                    params["next_page_token"] = next_page_token
                try:
                    self.last_metrics["api_calls_consumed"] += 1
                    data = self.context.http.get_json(endpoint, params=params, cache_ttl_seconds=3600)
                except Exception as exc:
                    self.last_metrics["failed_calls"] += 1
                    self.last_metrics["last_error"] = str(exc)
                    self.logger.warning("SerpAPI Google Jobs failed for %r: %s", query, exc)
                    break

                page_jobs = data.get("jobs_results", []) if isinstance(data, dict) else []
                if not isinstance(page_jobs, list):
                    page_jobs = []
                for item in page_jobs:
                    if not isinstance(item, dict):
                        continue
                    self.last_metrics["raw_items"] += 1
                    link, is_direct = self._apply_link(item)
                    company = first_nonempty(item.get("company_name"), item.get("company"))
                    title = first_nonempty(item.get("title"))
                    location = first_nonempty(item.get("location"), "United States")
                    key = self._dedupe_key(company, title, location, link)
                    loose_key = self._dedupe_key(company, title, location, "")
                    if not link or key in seen or loose_key in seen:
                        self.last_metrics["duplicates_removed"] += 1
                        continue
                    seen.add(key)
                    seen.add(loose_key)
                    if is_direct:
                        self.last_metrics["direct_apply_links"] += 1
                    description = strip_html(item.get("description"))
                    extensions = flatten_text(item.get("extensions"))
                    detected = item.get("detected_extensions") if isinstance(item.get("detected_extensions"), dict) else {}
                    employment_text = " ".join([extensions, flatten_text(detected), description[:500]])
                    jobs.append(
                        JobPosting(
                            company=company,
                            title=title,
                            location=location,
                            work_mode=infer_work_mode(location, description),
                            employment_type=infer_employment_type(employment_text),
                            posted_at=self._posted_at(item, since),
                            source="SerpAPI:Google Jobs",
                            apply_link=link,
                            description=description,
                        )
                    )
                pagination = data.get("serpapi_pagination", {}) if isinstance(data, dict) else {}
                next_page_token = first_nonempty(pagination.get("next_page_token")) if isinstance(pagination, dict) else ""
                if not next_page_token or page_number >= max_pages - 1:
                    break

        self.last_metrics["execution_time_seconds"] = round(time.perf_counter() - started, 3)
        return jobs[: max(limit * 3, limit)]

    def _queries(self, max_calls: int) -> list[str]:
        queries: list[str] = []
        for query in self.SEARCH_QUERIES:
            cleaned = normalize_space(query).lower()
            if cleaned and cleaned not in queries:
                queries.append(cleaned)
            if len(queries) >= max_calls:
                return queries
        return queries

    @staticmethod
    def _apply_link(item: dict) -> tuple[str, bool]:
        options = item.get("apply_options") or []
        if isinstance(options, list):
            direct_options = [
                option.get("link")
                for option in options
                if isinstance(option, dict)
                and option.get("link")
                and not SerpAPIAdapter._looks_like_aggregator(option.get("link", ""))
            ]
            if direct_options:
                return first_nonempty(*direct_options), True
            fallback_options = [option.get("link") for option in options if isinstance(option, dict) and option.get("link")]
            if fallback_options:
                link = first_nonempty(*fallback_options)
                return link, not SerpAPIAdapter._looks_like_aggregator(link)
        link = first_nonempty(item.get("share_link"), item.get("serpapi_link"))
        return link, False

    @staticmethod
    def _posted_at(item: dict, since: datetime) -> datetime | None:
        detected = item.get("detected_extensions") if isinstance(item.get("detected_extensions"), dict) else {}
        parsed = parse_datetime(first_nonempty(detected.get("posted_at"), item.get("posted_at")))
        if parsed:
            return parsed
        text = " ".join([flatten_text(detected), flatten_text(item.get("extensions"))])
        relative = SerpAPIAdapter._relative_posted_at(text)
        if relative:
            return relative
        return since if re.search(r"\btoday\b|\b24 hours?\b", text, re.I) else None

    @staticmethod
    def _relative_posted_at(text: str) -> datetime | None:
        value = normalize_space(text).lower()
        match = re.search(r"(\d+)\s+(minute|hour|day|week|month)s?\s+ago", value)
        if not match:
            return None
        amount = int(match.group(1))
        unit = match.group(2)
        if unit == "minute":
            delta = timedelta(minutes=amount)
        elif unit == "hour":
            delta = timedelta(hours=amount)
        elif unit == "day":
            delta = timedelta(days=amount)
        elif unit == "week":
            delta = timedelta(weeks=amount)
        else:
            delta = timedelta(days=amount * 30)
        return now_utc() - delta

    @staticmethod
    def _dedupe_key(company: str, title: str, location: str, link: str) -> str:
        host = urlparse(link).netloc.lower() if link else ""
        parts = [company, title, location, host]
        return "|".join(normalize_space(part).lower() for part in parts)

    @staticmethod
    def _looks_like_aggregator(link: str) -> bool:
        host = urlparse(link).netloc.lower()
        return any(token in host for token in ["google.", "linkedin.", "indeed.", "ziprecruiter.", "glassdoor."])
