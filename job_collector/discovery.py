from __future__ import annotations

import json
import re
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from html.parser import HTMLParser
from typing import Any
from urllib.parse import parse_qs, quote, quote_plus, unquote, urlparse

from .config import DiscoverySettings
from .filters import infer_employment_type, infer_work_mode
from .http import HttpClient
from .models import JobPosting
from .utils import display_name_from_token, first_nonempty, flatten_text, normalize_space, now_utc, parse_datetime, strip_html


@dataclass
class DiscoveryReport:
    urls_discovered: int = 0
    urls_successfully_parsed: int = 0
    urls_rejected: int = 0
    jobs_extracted: int = 0
    linkedin_urls_found: int = 0
    ats_urls_found: int = 0
    company_career_urls_found: int = 0
    aggregator_urls_rejected: int = 0
    brightdata_urls_found: int = 0
    serpapi_urls_found: int = 0
    merged_urls: int = 0
    deduplicated_urls: int = 0
    rows: list[dict[str, str]] = field(default_factory=list)
    provider_failures: dict[str, str] | None = None

    def __post_init__(self) -> None:
        if self.provider_failures is None:
            self.provider_failures = {}

    def merge(self, other: "DiscoveryReport") -> None:
        self.urls_discovered += other.urls_discovered
        self.urls_successfully_parsed += other.urls_successfully_parsed
        self.urls_rejected += other.urls_rejected
        self.jobs_extracted += other.jobs_extracted
        self.linkedin_urls_found += other.linkedin_urls_found
        self.ats_urls_found += other.ats_urls_found
        self.company_career_urls_found += other.company_career_urls_found
        self.aggregator_urls_rejected += other.aggregator_urls_rejected
        self.brightdata_urls_found += other.brightdata_urls_found
        self.serpapi_urls_found += other.serpapi_urls_found
        self.merged_urls += other.merged_urls
        self.deduplicated_urls += other.deduplicated_urls
        self.rows.extend(other.rows)
        self.provider_failures.update(other.provider_failures or {})


@dataclass(frozen=True)
class DiscoveryCandidate:
    query: str
    url: str
    title: str = ""
    snippet: str = ""
    provider: str = ""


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
    BAD_AGGREGATOR_DOMAINS = (
        "monster.com",
        "jooble.org",
        "talent.com",
        "bebee.com",
        "lensa.com",
        "jobleads.com",
        "simplyhired.com",
        "devitjobs.com",
        "career.io",
        "ziprecruiter.com",
        "glassdoor.com",
        "indeed.com",
        "google.com/search",
        "google.com/jobs",
    )
    ROLE_FAMILIES = [
        "Frontend Developer",
        "Frontend Engineer",
        "Front End Developer",
        "Front End Engineer",
        "React Developer",
        "React Engineer",
        "UI Developer",
        "UI Engineer",
        "JavaScript Developer",
        "TypeScript Developer",
        "Software Engineer Frontend",
        "Software Developer React",
        "Web Application Developer",
        "Junior Frontend Developer",
        "Early Career Frontend Engineer",
        "Software Engineer I",
        "Software Engineer New Grad",
    ]
    LOCATIONS = [
        "United States",
        "Remote",
        "New York",
        "San Francisco",
        "Seattle",
        "Austin",
        "Chicago",
        "Boston",
        "Dallas",
        "Atlanta",
        "Washington DC",
        "Cleveland",
        "Columbus",
        "Pittsburgh",
        "Raleigh",
        "Charlotte",
    ]
    SITE_TEMPLATES = [
        'site:linkedin.com/jobs/view "{keyword}" "{location}"',
        'site:greenhouse.io "{keyword}" "{location}"',
        'site:ashbyhq.com "{keyword}" "{location}"',
        'site:lever.co "{keyword}" "{location}"',
        'site:myworkdayjobs.com "{keyword}" "{location}"',
        'site:smartrecruiters.com "{keyword}" "{location}"',
        'site:icims.com "{keyword}" "{location}"',
    ]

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
        self.discovery_enabled = self._env_bool("DISCOVERY_ENABLED", self.settings.enabled)
        self.discovery_provider = self.env.get("DISCOVERY_PROVIDER", "").strip().lower()
        self.discovery_providers = [
            part.strip().lower()
            for part in self.env.get("DISCOVERY_PROVIDERS", "").split(",")
            if part.strip()
        ]
        self.max_queries = self._env_int("DISCOVERY_MAX_QUERIES", 60)
        self.max_results_per_query = self._env_int("DISCOVERY_MAX_RESULTS_PER_QUERY", 10)
        self.max_urls = self._env_int("DISCOVERY_MAX_URLS", self.settings.max_discovered_urls)

    def collect(self, since: datetime, limit: int) -> tuple[list[JobPosting], DiscoveryReport]:
        report = DiscoveryReport()
        if not self.discovery_enabled:
            self.logger.info("Discovery layer disabled")
            return [], report

        candidates = self.discover_urls(report)
        report.urls_discovered = len(candidates)
        jobs: list[JobPosting] = []
        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            future_to_candidate = {executor.submit(self.extract_jobs_from_url, candidate): candidate for candidate in candidates}
            for future in as_completed(future_to_candidate):
                candidate = future_to_candidate[future]
                try:
                    extracted = future.result()
                except Exception as exc:
                    self.logger.debug("Rejected discovered URL %s: %s", candidate.url, exc)
                    report.urls_rejected += 1
                    self._record_row(report, candidate, "no", f"parse error: {exc}")
                    continue
                if extracted:
                    report.urls_successfully_parsed += 1
                    jobs.extend(extracted)
                    self._record_row(report, candidate, "yes", "")
                else:
                    report.urls_rejected += 1
                    self._record_row(report, candidate, "no", "no parser/result")
        report.jobs_extracted = len(jobs)
        return jobs[: max(limit * 5, limit)], report

    def discover_urls(self, report: DiscoveryReport) -> list[DiscoveryCandidate]:
        queries = self._queries()
        seen: dict[str, int] = {}
        candidates: list[DiscoveryCandidate] = []

        providers = self._enabled_providers()
        for provider_name in providers:
            provider = getattr(self, f"_search_{provider_name}", None)
            if provider is None:
                report.provider_failures[provider_name] = "provider not implemented"
                continue
            for query in queries:
                try:
                    for candidate in provider(query):
                        normalized = self._normalize_url(candidate.url)
                        if normalized:
                            report.merged_urls += 1
                            if provider_name == "brightdata":
                                report.brightdata_urls_found += 1
                            elif provider_name == "serpapi":
                                report.serpapi_urls_found += 1
                        normalized_candidate = DiscoveryCandidate(
                            query=candidate.query,
                            url=normalized,
                            title=candidate.title,
                            snippet=candidate.snippet,
                            provider=provider_name,
                        )
                        if not normalized:
                            continue
                        if normalized in seen:
                            existing_index = seen[normalized]
                            existing = candidates[existing_index]
                            existing_providers = {
                                part.strip()
                                for part in existing.provider.split(",")
                                if part.strip()
                            }
                            existing_providers.add(provider_name)
                            candidates[existing_index] = DiscoveryCandidate(
                                query=existing.query,
                                url=existing.url,
                                title=existing.title,
                                snippet=existing.snippet,
                                provider=",".join(sorted(existing_providers)),
                            )
                            continue
                        platform = self._platform_detected(normalized)
                        if self._is_bad_aggregator(normalized):
                            report.aggregator_urls_rejected += 1
                            self._record_row(report, normalized_candidate, "no", "bad aggregator domain")
                            continue
                        if not self._looks_like_job_url(normalized):
                            self._record_row(report, normalized_candidate, "no", "not recognized job url")
                            continue
                        seen[normalized] = len(candidates)
                        if platform == "LinkedIn":
                            report.linkedin_urls_found += 1
                        elif platform in {"Greenhouse", "Ashby", "Lever", "Workday", "SmartRecruiters", "iCIMS"}:
                            report.ats_urls_found += 1
                        elif platform == "Company Careers":
                            report.company_career_urls_found += 1
                        candidates.append(normalized_candidate)
                        if len(candidates) >= self.max_urls:
                            report.deduplicated_urls = len(candidates)
                            return candidates
                except Exception as exc:
                    report.provider_failures[provider_name] = str(exc)
                    self.logger.warning("Discovery provider %s failed for query %r: %s", provider_name, query, exc)
        report.deduplicated_urls = len(candidates)
        return candidates

    def extract_jobs_from_url(self, candidate: DiscoveryCandidate) -> list[JobPosting]:
        url = candidate.url
        parsed = urlparse(url)
        host = parsed.netloc.lower()
        if "linkedin.com" in host:
            job = self._extract_linkedin_from_search(candidate)
            return [job] if job else []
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
        if "smartrecruiters.com" in host:
            jobs = self._extract_json_ld(url)
            if jobs:
                return jobs
        if "icims.com" in host or "myworkdayjobs.com" in host:
            jobs = self._extract_json_ld(url)
            if jobs:
                return jobs
        return self._extract_json_ld(url)

    def _queries(self) -> list[str]:
        queries = []
        for keyword in self.ROLE_FAMILIES:
            for location in self.LOCATIONS:
                for template in self.SITE_TEMPLATES:
                    queries.append(template.format(keyword=keyword, location=location))
                    if len(queries) >= self.max_queries:
                        return queries
        return queries

    def _search_serpapi(self, query: str) -> list[DiscoveryCandidate]:
        api_key = self.env.get("SERPAPI_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("SERPAPI_API_KEY is not set")
        data = self.http.get_json(
            "https://serpapi.com/search.json",
            params={"engine": "google", "q": query, "api_key": api_key, "num": self.max_results_per_query, "gl": "us", "hl": "en"},
            cache_ttl_seconds=86400,
        )
        return [
            DiscoveryCandidate(
                query=query,
                url=item.get("link", ""),
                title=normalize_space(item.get("title")),
                snippet=normalize_space(item.get("snippet")),
                provider="serpapi",
            )
            for item in data.get("organic_results", [])
            if isinstance(item, dict)
        ]

    def _search_brightdata(self, query: str) -> list[DiscoveryCandidate]:
        api_key = first_nonempty(
            self.env.get("BRIGHTDATA_API_KEY"),
            self.env.get("BRIGHT_DATA_API_KEY"),
        )
        zone = first_nonempty(
            self.env.get("BRIGHTDATA_SERP_ZONE"),
            self.env.get("BRIGHTDATA_SERP_API_ZONE"),
            self.env.get("BRIGHT_DATA_SERP_ZONE"),
        )
        if not api_key or not zone:
            raise RuntimeError("BRIGHTDATA_API_KEY/BRIGHTDATA_SERP_ZONE are not set")
        endpoint = first_nonempty(self.env.get("BRIGHTDATA_SERP_ENDPOINT"), "https://api.brightdata.com/request")
        search_url = f"https://www.google.com/search?q={quote_plus(query)}&hl=en&gl=us&num={self.max_results_per_query}&pws=0"
        data = self.http.post_json(
            endpoint,
            payload={
                "zone": zone,
                "url": search_url,
                "format": "raw",
                "data_format": "parsed_light",
            },
            headers={"Authorization": f"Bearer {api_key}"},
            cache_ttl_seconds=86400,
        )
        parsed = self._brightdata_payload(data)
        organic = parsed.get("organic") or parsed.get("results") or []
        if not isinstance(organic, list):
            return []
        return [
            DiscoveryCandidate(
                query=query,
                url=first_nonempty(item.get("link"), item.get("url")),
                title=normalize_space(item.get("title")),
                snippet=normalize_space(first_nonempty(item.get("description"), item.get("snippet"))),
                provider="brightdata",
            )
            for item in organic
            if isinstance(item, dict)
        ]

    def _search_google_custom_search(self, query: str) -> list[DiscoveryCandidate]:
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
        return [
            DiscoveryCandidate(query=query, url=item.get("link", ""), title=normalize_space(item.get("title")), snippet=normalize_space(item.get("snippet")))
            for item in data.get("items", [])
            if isinstance(item, dict)
        ]

    def _search_bing(self, query: str) -> list[DiscoveryCandidate]:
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
        return [
            DiscoveryCandidate(query=query, url=item.get("url", ""), title=normalize_space(item.get("name")), snippet=normalize_space(item.get("snippet")))
            for item in webpages
            if isinstance(item, dict)
        ]

    def _search_brave(self, query: str) -> list[DiscoveryCandidate]:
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
        return [
            DiscoveryCandidate(query=query, url=item.get("url", ""), title=normalize_space(item.get("title")), snippet=normalize_space(item.get("description")))
            for item in results
            if isinstance(item, dict)
        ]

    def _extract_linkedin_from_search(self, candidate: DiscoveryCandidate) -> JobPosting | None:
        title_text = normalize_space(candidate.title)
        snippet = normalize_space(candidate.snippet)
        title = title_text
        company = ""
        for separator in [" - ", " at ", " | "]:
            if separator in title_text:
                parts = [part.strip() for part in title_text.split(separator) if part.strip()]
                if len(parts) >= 2:
                    title = parts[0]
                    company = parts[1]
                    break
        title = re.sub(r"\s*\|\s*LinkedIn.*$", "", title, flags=re.I)
        company = re.sub(r"\s*\|\s*LinkedIn.*$", "", company, flags=re.I)
        if not company:
            match = re.search(r"\bat\s+([A-Z][A-Za-z0-9&.,' -]{2,60})", title_text)
            if match:
                company = match.group(1)
        location = "United States"
        loc_match = re.search(
            r"\b(Remote|New York|San Francisco|Seattle|Austin|Chicago|Boston|Dallas|Atlanta|Washington DC|Cleveland|Columbus|Pittsburgh|Raleigh|Charlotte|[A-Z][a-z]+,\s*[A-Z]{2})\b",
            f"{title_text} {snippet}",
        )
        if loc_match:
            location = loc_match.group(1)
        if not title or not company:
            return None
        text = f"{title_text} {snippet}"
        return JobPosting(
            company=company,
            title=title,
            location=location,
            work_mode=infer_work_mode(location, text),
            employment_type=infer_employment_type(text),
            posted_at=self._relative_posted_at(text),
            source="Discovery:LinkedIn",
            apply_link=candidate.url,
            description=text,
        )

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
        if self._is_bad_aggregator(lower):
            return False
        if "linkedin.com/jobs/view" in lower:
            return True
        return any(hint in lower for hint in self.ATS_HOST_HINTS)

    def _enabled_providers(self) -> list[str]:
        if self.discovery_providers:
            return self._unique_providers(self.discovery_providers)
        if self.discovery_provider:
            return [self.discovery_provider]
        providers = [name for name, enabled in self.settings.providers.items() if enabled]
        if self.settings.providers.get("serpapi") or self.env.get("SERPAPI_API_KEY"):
            if "serpapi" not in providers:
                providers.insert(0, "serpapi")
        if self.settings.providers.get("brightdata") or self.env.get("BRIGHTDATA_API_KEY"):
            if "brightdata" not in providers:
                providers.append("brightdata")
        return providers

    @staticmethod
    def _unique_providers(providers: list[str]) -> list[str]:
        unique: list[str] = []
        for provider in providers:
            if provider and provider not in unique:
                unique.append(provider)
        return unique

    def _platform_detected(self, url: str) -> str:
        lower = url.lower()
        if "linkedin.com/jobs/view" in lower:
            return "LinkedIn"
        if "greenhouse.io" in lower:
            return "Greenhouse"
        if "ashbyhq.com" in lower:
            return "Ashby"
        if "lever.co" in lower:
            return "Lever"
        if "myworkdayjobs.com" in lower or "workdayjobs.com" in lower:
            return "Workday"
        if "smartrecruiters.com" in lower:
            return "SmartRecruiters"
        if "icims.com" in lower:
            return "iCIMS"
        if "/careers/" in lower or "/jobs/" in lower or "careers." in lower:
            return "Company Careers"
        return "Unknown"

    def _domain(self, url: str) -> str:
        return urlparse(url).netloc.lower()

    def _is_bad_aggregator(self, url: str) -> bool:
        lower = url.lower()
        host = urlparse(url).netloc.lower()
        return any(domain in host or domain in lower for domain in self.BAD_AGGREGATOR_DOMAINS)

    def _record_row(self, report: DiscoveryReport, candidate: DiscoveryCandidate, parsed: str, reason: str) -> None:
        report.rows.append(
            {
                "Provider": candidate.provider,
                "Query": candidate.query,
                "URL": candidate.url,
                "Domain": self._domain(candidate.url),
                "Platform Detected": self._platform_detected(candidate.url),
                "Parsed": parsed,
                "Rejection Reason": reason,
            }
        )

    @staticmethod
    def _brightdata_payload(data: Any) -> dict[str, Any]:
        if not isinstance(data, dict):
            return {}
        for key in ("body", "data", "content"):
            value = data.get(key)
            if isinstance(value, dict):
                return value
            if isinstance(value, str):
                try:
                    parsed = json.loads(value)
                except json.JSONDecodeError:
                    continue
                if isinstance(parsed, dict):
                    return parsed
        return data

    @staticmethod
    def _relative_posted_at(text: str) -> datetime | None:
        value = normalize_space(text).lower()
        if re.search(r"\btoday\b|\bjust posted\b", value):
            return now_utc()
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

    def _env_int(self, key: str, default: int) -> int:
        try:
            return int(self.env.get(key, os.environ.get(key, default)))
        except (TypeError, ValueError):
            return default

    def _env_bool(self, key: str, default: bool) -> bool:
        value = str(self.env.get(key, os.environ.get(key, ""))).strip().lower()
        if value in {"true", "1", "yes", "on"}:
            return True
        if value in {"false", "0", "no", "off"}:
            return False
        return default
