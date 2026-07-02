from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timedelta
from html.parser import HTMLParser
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urljoin, urlparse

from .config import DiscoverySettings
from .filters import infer_employment_type, infer_work_mode
from .http import HttpClient
from .models import JobPosting
from .utils import display_name_from_token, first_nonempty, flatten_text, normalize_space, parse_datetime, strip_html


@dataclass
class DiscoveryReport:
    urls_discovered: int = 0
    urls_successfully_parsed: int = 0
    urls_rejected: int = 0
    jobs_extracted: int = 0
    provider_failures: dict[str, str] | None = None

    def __post_init__(self) -> None:
        if self.provider_failures is None:
            self.provider_failures = {}

    def merge(self, other: "DiscoveryReport") -> None:
        self.urls_discovered += other.urls_discovered
        self.urls_successfully_parsed += other.urls_successfully_parsed
        self.urls_rejected += other.urls_rejected
        self.jobs_extracted += other.jobs_extracted
        self.provider_failures.update(other.provider_failures or {})


class ScriptJsonExtractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self.scripts: list[str] = []
        self._capture = False
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs):
        attrs_dict = {key.lower(): value for key, value in attrs}
        if tag.lower() == "script" and attrs_dict.get("type", "").lower() == "application/ld+json":
            self._capture = True
            self._parts = []

    def handle_data(self, data: str):
        if self._capture:
            self._parts.append(data)

    def handle_endtag(self, tag: str):
        if tag.lower() == "script" and self._capture:
            self.scripts.append("".join(self._parts).strip())
            self._capture = False
            self._parts = []


class DiscoveryEngine:
    ATS_HOST_HINTS = (
        "boards.greenhouse.io",
        "job-boards.greenhouse.io",
        "jobs.lever.co",
        "jobs.ashbyhq.com",
        "myworkdayjobs.com",
        "workdayjobs.com",
        "greenhouse",
        "lever",
        "ashby",
        "workday",
        "smartrecruiters",
        "workable",
        "recruitee",
        "applytojob",
        "jobvite",
        "icims",
        "careers.",
        "/careers/",
        "/jobs/",
    )

    def __init__(
        self,
        *,
        http: HttpClient,
        logger,
        env: dict[str, str],
        settings: DiscoverySettings,
        target_keywords: list[str],
        max_workers: int,
    ):
        self.http = http
        self.logger = logger.getChild("discovery")
        self.env = env
        self.settings = settings
        self.target_keywords = target_keywords
        self.max_workers = max(2, min(max_workers, 12))

    def collect(self, since: datetime, limit: int) -> tuple[list[JobPosting], DiscoveryReport]:
        report = DiscoveryReport()
        if not self.settings.enabled:
            self.logger.info("Discovery layer disabled")
            return [], report

        urls = self.discover_urls(report)
        report.urls_discovered = len(urls)
        jobs: list[JobPosting] = []
        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            future_to_url = {executor.submit(self.extract_jobs_from_url, url): url for url in urls}
            for future in as_completed(future_to_url):
                url = future_to_url[future]
                try:
                    extracted = future.result()
                except Exception as exc:
                    self.logger.debug("Rejected discovered URL %s: %s", url, exc)
                    report.urls_rejected += 1
                    continue
                if extracted:
                    report.urls_successfully_parsed += 1
                    jobs.extend(extracted)
                else:
                    report.urls_rejected += 1
        report.jobs_extracted = len(jobs)
        return jobs[: max(limit * 5, limit)], report

    def discover_urls(self, report: DiscoveryReport) -> list[str]:
        queries = self._queries()
        seen: set[str] = set()
        urls: list[str] = []

        for provider_name, enabled in self.settings.providers.items():
            if not enabled:
                continue
            provider = getattr(self, f"_search_{provider_name}", None)
            if provider is None:
                report.provider_failures[provider_name] = "provider not implemented"
                continue
            for query in queries:
                try:
                    for url in provider(query):
                        normalized = self._normalize_url(url)
                        if not normalized or normalized in seen or not self._looks_like_job_url(normalized):
                            continue
                        seen.add(normalized)
                        urls.append(normalized)
                        if len(urls) >= self.settings.max_discovered_urls:
                            return urls
                except Exception as exc:
                    report.provider_failures[provider_name] = str(exc)
                    self.logger.warning("Discovery provider %s failed for query %r: %s", provider_name, query, exc)
        return urls

    def extract_jobs_from_url(self, url: str) -> list[JobPosting]:
        parsed = urlparse(url)
        host = parsed.netloc.lower()
        if "greenhouse.io" in host:
            jobs = self._extract_greenhouse(url)
            if jobs:
                return jobs
        if "jobs.lever.co" in host:
            jobs = self._extract_lever(url)
            if jobs:
                return jobs
        if "jobs.ashbyhq.com" in host:
            jobs = self._extract_ashby(url)
            if jobs:
                return jobs
        return self._extract_json_ld(url)

    def _queries(self) -> list[str]:
        templates = [
            '"{keyword}" "United States" "Apply"',
            '"{keyword}" "Remote" "Apply"',
            '"{keyword}" "React" "United States" "Apply"',
            '"W2 {keyword}" "United States"',
            '"Contract {keyword}" "United States"',
            'site:boards.greenhouse.io "{keyword}" "United States"',
            'site:job-boards.greenhouse.io "{keyword}" "United States"',
            'site:jobs.lever.co "{keyword}" "United States"',
            'site:jobs.ashbyhq.com "{keyword}" "Remote"',
            'site:myworkdayjobs.com "{keyword}" "United States"',
            'site:smartrecruiters.com "{keyword}" "United States"',
            'site:apply.workable.com "{keyword}" "United States"',
            'site:bamboohr.com "{keyword}" "United States"',
            '"{keyword}" "Apply" "United States" "Greenhouse"',
            '"{keyword}" "Apply" "United States" "Lever"',
            '"{keyword}" "W2" "United States"',
            '"{keyword}" "contract" "W2" "United States"',
        ]
        selected_templates = templates[: max(1, self.settings.queries_per_keyword)]
        queries = []
        for keyword in self.target_keywords:
            for template in selected_templates:
                queries.append(template.format(keyword=keyword))
        return queries

    def _search_serpapi(self, query: str) -> list[str]:
        api_key = self.env.get("SERPAPI_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("SERPAPI_API_KEY is not set")
        data = self.http.get_json(
            "https://serpapi.com/search.json",
            params={"engine": "google", "q": query, "api_key": api_key, "num": 10},
            cache_ttl_seconds=86400,
        )
        return [item.get("link", "") for item in data.get("organic_results", []) if isinstance(item, dict)]

    def _search_google_custom_search(self, query: str) -> list[str]:
        api_key = first_nonempty(
            self.env.get("GOOGLE_CSE_API_KEY"),
            self.env.get("GOOGLE_CUSTOM_SEARCH_API_KEY"),
        )
        cx = first_nonempty(
            self.env.get("GOOGLE_CSE_ID"),
            self.env.get("GOOGLE_CUSTOM_SEARCH_CX"),
        )
        if not api_key or not cx:
            raise RuntimeError("GOOGLE_CSE_API_KEY/GOOGLE_CSE_ID are not set")
        data = self.http.get_json(
            "https://www.googleapis.com/customsearch/v1",
            params={"key": api_key, "cx": cx, "q": query, "num": 10},
            cache_ttl_seconds=86400,
        )
        return [item.get("link", "") for item in data.get("items", []) if isinstance(item, dict)]

    def _search_bing(self, query: str) -> list[str]:
        api_key = self.env.get("BING_SEARCH_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("BING_SEARCH_API_KEY is not set")
        data = self.http.get_json(
            "https://api.bing.microsoft.com/v7.0/search",
            params={"q": query, "count": 10, "responseFilter": "Webpages"},
            headers={"Ocp-Apim-Subscription-Key": api_key},
            cache_ttl_seconds=86400,
        )
        webpages = data.get("webPages", {}).get("value", [])
        return [item.get("url", "") for item in webpages if isinstance(item, dict)]

    def _search_brave(self, query: str) -> list[str]:
        api_key = self.env.get("BRAVE_SEARCH_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("BRAVE_SEARCH_API_KEY is not set")
        data = self.http.get_json(
            "https://api.search.brave.com/res/v1/web/search",
            params={"q": query, "count": 10},
            headers={"X-Subscription-Token": api_key, "Accept": "application/json"},
            cache_ttl_seconds=86400,
        )
        results = data.get("web", {}).get("results", [])
        return [item.get("url", "") for item in results if isinstance(item, dict)]

    def _extract_greenhouse(self, url: str) -> list[JobPosting]:
        parsed = urlparse(url)
        parts = [part for part in parsed.path.split("/") if part]
        if len(parts) < 3 or parts[-2] != "jobs":
            return []
        board = parts[0]
        job_id = parts[-1]
        data = self.http.get_json(
            f"https://boards-api.greenhouse.io/v1/boards/{quote(board)}/jobs/{quote(job_id)}",
            params={"content": "true"},
            cache_ttl_seconds=86400,
        )
        location = first_nonempty((data.get("location") or {}).get("name"), flatten_text(data.get("offices")), "Unknown")
        description = " ".join([strip_html(data.get("content")), flatten_text(data.get("metadata"))])
        text = f"{data.get('title', '')} {location} {description}"
        return [
            JobPosting(
                company=display_name_from_token(board),
                title=first_nonempty(data.get("title")),
                location=location,
                work_mode=infer_work_mode(location, text),
                employment_type=infer_employment_type(text),
                posted_at=parse_datetime(first_nonempty(data.get("first_published_at"), data.get("updated_at"))),
                source=f"Discovery:Greenhouse:{board}",
                apply_link=first_nonempty(data.get("absolute_url"), url),
                description=description,
            )
        ]

    def _extract_lever(self, url: str) -> list[JobPosting]:
        parsed = urlparse(url)
        parts = [part for part in parsed.path.split("/") if part]
        if len(parts) < 2:
            return []
        company, posting_id = parts[0], parts[1]
        data = self.http.get_json(
            f"https://api.lever.co/v0/postings/{quote(company)}/{quote(posting_id)}",
            params={"mode": "json"},
            cache_ttl_seconds=86400,
        )
        categories = data.get("categories") or {}
        location = first_nonempty(categories.get("location"), flatten_text(categories.get("allLocations")), "Unknown")
        description = " ".join([strip_html(data.get("descriptionPlain")), strip_html(data.get("description"))])
        text = " ".join([data.get("text") or "", location, categories.get("commitment") or "", data.get("workplaceType") or "", description])
        return [
            JobPosting(
                company=display_name_from_token(company),
                title=first_nonempty(data.get("text")),
                location=location,
                work_mode=infer_work_mode(location, text),
                employment_type=infer_employment_type(text),
                posted_at=parse_datetime(first_nonempty(data.get("createdAt"), data.get("updatedAt"))),
                source=f"Discovery:Lever:{company}",
                apply_link=first_nonempty(data.get("applyUrl"), data.get("hostedUrl"), url),
                description=description,
            )
        ]

    def _extract_ashby(self, url: str) -> list[JobPosting]:
        parsed = urlparse(url)
        parts = [unquote(part) for part in parsed.path.split("/") if part]
        if len(parts) < 2:
            return []
        org, job_id = parts[0], parts[1]
        data = self.http.get_json(f"https://api.ashbyhq.com/posting-api/job-board/{quote(org)}", cache_ttl_seconds=86400)
        company = first_nonempty(data.get("organizationName"), display_name_from_token(org))
        for item in data.get("jobs", []):
            item_id = first_nonempty(item.get("id"), item.get("jobId"))
            item_url = first_nonempty(item.get("jobUrl"), item.get("externalLink"))
            if job_id not in {item_id, item_url.rstrip("/").split("/")[-1]}:
                continue
            location = first_nonempty(item.get("locationName"), flatten_text(item.get("location")), "Unknown")
            description = " ".join([strip_html(item.get("descriptionHtml")), strip_html(item.get("description"))])
            text = " ".join([item.get("title") or "", location, item.get("employmentType") or "", item.get("locationType") or "", description])
            return [
                JobPosting(
                    company=company,
                    title=first_nonempty(item.get("title")),
                    location=location,
                    work_mode=infer_work_mode(location, text),
                    employment_type=infer_employment_type(text),
                    posted_at=parse_datetime(first_nonempty(item.get("publishedDate"), item.get("createdAt"), item.get("updatedAt"))),
                    source=f"Discovery:Ashby:{org}",
                    apply_link=first_nonempty(item.get("applyUrl"), item_url, url),
                    description=description,
                )
            ]
        return []

    def _extract_json_ld(self, url: str) -> list[JobPosting]:
        html = self.http.get(url, cache_ttl_seconds=86400).text
        extractor = ScriptJsonExtractor()
        extractor.feed(html)
        jobs: list[JobPosting] = []
        for raw_script in extractor.scripts:
            for item in self._iter_json_ld(raw_script):
                if not isinstance(item, dict) or item.get("@type") != "JobPosting":
                    continue
                job = self._json_ld_to_job(item, url)
                if job:
                    jobs.append(job)
        return jobs

    def _json_ld_to_job(self, item: dict[str, Any], url: str) -> JobPosting | None:
        company_data = item.get("hiringOrganization") or {}
        location = self._location_from_json_ld(item)
        description = strip_html(item.get("description"))
        title = first_nonempty(item.get("title"))
        apply_link = first_nonempty(
            item.get("directApplyUrl"),
            item.get("url"),
            item.get("sameAs"),
            url,
        )
        if not title or not apply_link:
            return None
        text = " ".join([title, location, flatten_text(item.get("employmentType")), description])
        return JobPosting(
            company=first_nonempty(company_data.get("name"), urlparse(url).netloc),
            title=title,
            location=first_nonempty(location, "Unknown"),
            work_mode=infer_work_mode(location, text),
            employment_type=infer_employment_type(text),
            posted_at=parse_datetime(first_nonempty(item.get("datePosted"), item.get("validThrough"))),
            source=f"Discovery:JSON-LD:{urlparse(url).netloc}",
            apply_link=apply_link,
            description=text,
        )

    @staticmethod
    def _iter_json_ld(raw_script: str):
        try:
            data = json.loads(raw_script)
        except json.JSONDecodeError:
            return
        queue = [data]
        while queue:
            item = queue.pop(0)
            if isinstance(item, list):
                queue.extend(item)
            elif isinstance(item, dict):
                if "@graph" in item:
                    queue.extend(item["@graph"] if isinstance(item["@graph"], list) else [item["@graph"]])
                yield item

    @staticmethod
    def _location_from_json_ld(item: dict[str, Any]) -> str:
        locations = item.get("jobLocation") or item.get("applicantLocationRequirements") or []
        if isinstance(locations, dict):
            locations = [locations]
        values = []
        for location in locations if isinstance(locations, list) else []:
            if not isinstance(location, dict):
                continue
            address = location.get("address") or location
            if isinstance(address, dict):
                values.append(
                    ", ".join(
                        part
                        for part in [
                            first_nonempty(address.get("addressLocality")),
                            first_nonempty(address.get("addressRegion")),
                            first_nonempty(address.get("addressCountry"), address.get("name")),
                        ]
                        if part
                    )
                )
            else:
                values.append(str(address))
        if item.get("jobLocationType") == "TELECOMMUTE":
            values.insert(0, "Remote, United States")
        return " / ".join(value for value in values if value)

    @staticmethod
    def _normalize_url(url: str) -> str:
        if not url:
            return ""
        parsed = urlparse(url.strip())
        if parsed.netloc in {"www.google.com", "google.com"} and parsed.path == "/url":
            query_url = parse_qs(parsed.query).get("q", [""])[0]
            parsed = urlparse(query_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            return ""
        clean_query = parse_qs(parsed.query)
        query = "&".join(
            f"{quote(key)}={quote(values[0])}"
            for key, values in sorted(clean_query.items())
            if key.lower() not in {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "ref"}
            and values
        )
        normalized = parsed._replace(fragment="", query=query).geturl()
        return normalized.rstrip("/")

    def _looks_like_job_url(self, url: str) -> bool:
        lower = url.lower()
        blocked_hosts = ["linkedin.com", "indeed.com", "google.com/search", "google.com/jobs"]
        if any(host in lower for host in blocked_hosts):
            return False
        return any(hint in lower for hint in self.ATS_HOST_HINTS)
