from __future__ import annotations

import argparse
import csv
import json
import logging
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote_plus, urlparse

import requests

from job_collector.config import env_key_loaded, load_startup_env


QUERIES = [
    'site:linkedin.com/jobs/view "Frontend Developer" "United States"',
    'site:linkedin.com/jobs/view "React Developer" "United States"',
    'site:greenhouse.io "Frontend Engineer" "United States"',
    'site:ashbyhq.com "React Developer" "United States"',
    'site:lever.co "Frontend Developer" "United States"',
]

CSV_COLUMNS = [
    "Provider",
    "Query",
    "Title",
    "URL",
    "Domain",
    "Snippet",
    "Detected Platform",
    "Is Job URL",
    "Rejected Reason",
]

BAD_AGGREGATOR_DOMAINS = {
    "indeed.com",
    "monster.com",
    "jooble.org",
    "talent.com",
    "devitjobs.com",
    "bebee.com",
    "jobleads.com",
    "lensa.com",
    "simplyhired.com",
    "ziprecruiter.com",
    "glassdoor.com",
}

OTHER_ATS_DOMAINS = {
    "workable.com",
    "jobvite.com",
    "bamboohr.com",
    "recruitee.com",
    "breezy.hr",
    "jazz.co",
    "paylocity.com",
    "adp.com",
    "oraclecloud.com",
    "successfactors.com",
    "ultipro.com",
    "ukg.com",
}


@dataclass(frozen=True)
class SerpResult:
    provider: str
    query: str
    title: str
    url: str
    snippet: str

    @property
    def domain(self) -> str:
        return normalize_domain(self.url)

    @property
    def platform(self) -> str:
        return detect_platform(self.url)

    @property
    def rejected_reason(self) -> str:
        if not self.url:
            return "missing_url"
        if is_bad_aggregator(self.domain):
            return "bad_aggregator"
        if not is_likely_job_url(self.url, self.platform):
            return "not_likely_job_url"
        return ""

    @property
    def is_job_url(self) -> bool:
        return not self.rejected_reason

    def csv_row(self) -> dict[str, str]:
        return {
            "Provider": self.provider,
            "Query": self.query,
            "Title": self.title,
            "URL": self.url,
            "Domain": self.domain,
            "Snippet": self.snippet,
            "Detected Platform": self.platform,
            "Is Job URL": "yes" if self.is_job_url else "no",
            "Rejected Reason": self.rejected_reason,
        }


def main() -> int:
    parser = argparse.ArgumentParser(description="Smoke-test Bright Data SERP for job URL discovery.")
    parser.add_argument("--output", default="brightdata_serp_test.csv")
    parser.add_argument("--summary", default="brightdata_serp_summary.md")
    parser.add_argument("--endpoint", default="https://api.brightdata.com/request")
    parser.add_argument("--serpapi-endpoint", default="")
    parser.add_argument("--timeout", type=int, default=30)
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    logger = logging.getLogger("brightdata_serp_smoke")

    env = load_startup_env(".env")
    api_key = first_env(env, "BRIGHTDATA_API_KEY", "BRIGHT_DATA_API_KEY")
    zone = first_env(env, "BRIGHTDATA_SERP_ZONE", "BRIGHTDATA_SERP_API_ZONE", "BRIGHT_DATA_SERP_ZONE")
    serpapi_key = first_env(env, "SERPAPI_API_KEY")
    serpapi_endpoint = args.serpapi_endpoint or env.get("SERPAPI_ENDPOINT", "https://serpapi.com/search.json").strip()
    logger.info("BRIGHTDATA_API_KEY loaded: %s", "yes" if api_key else "no")
    logger.info("Bright Data SERP zone loaded: %s", "yes" if zone else "no")
    logger.info("SERPAPI_API_KEY loaded: %s", "yes" if serpapi_key else "no")

    if not api_key or not zone:
        write_csv([], args.output)
        print("Bright Data SERP smoke test skipped: missing BRIGHTDATA_API_KEY and/or BRIGHTDATA_SERP_ZONE.")
        print("No Bright Data API calls were made.")
        print(f"CSV: {args.output}")
        return 0

    results: list[SerpResult] = []
    for query in QUERIES:
        logger.info("Running Bright Data SERP query: %s", query)
        results.extend(fetch_brightdata_serp(args.endpoint, api_key, zone, query, args.timeout))
        if serpapi_key:
            logger.info("Running SerpAPI organic query: %s", query)
            results.extend(fetch_serpapi(serpapi_endpoint, serpapi_key, query, args.timeout))

    write_csv(results, args.output)
    write_summary(results, args.summary)
    print_summary(results)
    print(f"CSV: {args.output}")
    print(f"Summary: {args.summary}")
    return 0


def fetch_brightdata_serp(endpoint: str, api_key: str, zone: str, query: str, timeout: int) -> list[SerpResult]:
    search_url = f"https://www.google.com/search?q={quote_plus(query)}&hl=en&gl=us&num=10&pws=0"
    payload = {
        "zone": zone,
        "url": search_url,
        "format": "raw",
        "data_format": "parsed_light",
    }
    response = requests.post(
        endpoint,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json=payload,
        timeout=timeout,
    )
    response.raise_for_status()
    data = parse_response_json(response)
    organic = data.get("organic") or data.get("results") or []
    if not isinstance(organic, list):
        return []

    rows: list[SerpResult] = []
    for item in organic:
        if not isinstance(item, dict):
            continue
        url = first_text(item.get("link"), item.get("url"))
        rows.append(
            SerpResult(
                provider="Bright Data SERP",
                query=query,
                title=first_text(item.get("title")),
                url=url,
                snippet=first_text(item.get("description"), item.get("snippet")),
            )
        )
    return rows


def fetch_serpapi(endpoint: str, api_key: str, query: str, timeout: int) -> list[SerpResult]:
    response = requests.get(
        endpoint,
        params={
            "engine": "google",
            "q": query,
            "google_domain": "google.com",
            "gl": "us",
            "hl": "en",
            "num": 10,
            "api_key": api_key,
        },
        timeout=timeout,
    )
    response.raise_for_status()
    data = response.json()
    organic = data.get("organic_results", []) if isinstance(data, dict) else []
    if not isinstance(organic, list):
        return []
    rows: list[SerpResult] = []
    for item in organic:
        if not isinstance(item, dict):
            continue
        rows.append(
            SerpResult(
                provider="SerpAPI",
                query=query,
                title=first_text(item.get("title")),
                url=first_text(item.get("link")),
                snippet=first_text(item.get("snippet"), item.get("description")),
            )
        )
    return rows


def parse_response_json(response: requests.Response) -> dict:
    try:
        data = response.json()
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    for key in ("body", "data", "content"):
        value = data.get(key)
        if isinstance(value, dict):
            return value
        if isinstance(value, str):
            try:
                parsed = json.loads(value)
            except ValueError:
                continue
            if isinstance(parsed, dict):
                return parsed
    return data


def write_csv(results: list[SerpResult], output_path: str | Path) -> None:
    path = Path(output_path)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        writer.writerows(result.csv_row() for result in results)


def print_summary(results: list[SerpResult]) -> None:
    for provider, stats in provider_stats(results).items():
        print(f"{provider}:")
        print(f"  total results: {stats['total_urls']}")
        print(f"  unique URLs: {stats['unique_urls']}")
        print(f"  duplicate URLs: {stats['duplicate_urls']}")
        print(f"  LinkedIn URLs: {stats['linkedin_job_urls']}")
        print(f"  ATS URLs: {stats['ats_urls']}")
        print(f"  bad aggregator URLs: {stats['aggregator_urls']}")
        print(f"  likely usable job URLs: {stats['likely_usable_job_urls']}")


def write_summary(results: list[SerpResult], output_path: str | Path) -> None:
    stats = provider_stats(results)
    bright = stats.get("Bright Data SERP", empty_stats())
    serp = stats.get("SerpAPI", empty_stats())
    recommendation = recommend_provider(bright, serp)
    lines = [
        "# Bright Data SERP Evaluation",
        "",
        "Standalone evaluation only. The main collector, scoring, memory, and jobs.csv were not modified.",
        "",
        "## Queries",
        "",
        *[f"- `{query}`" for query in QUERIES],
        "",
        "## Provider Summary",
        "",
        "| Provider | Total URLs | Unique URLs | Duplicate URLs | LinkedIn Jobs | Greenhouse | Ashby | Lever | Workday | SmartRecruiters | iCIMS | Company Career | Other ATS | Aggregators | Avg URLs / Query | Likely Usable |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for provider in ["Bright Data SERP", "SerpAPI"]:
        item = stats.get(provider, empty_stats())
        lines.append(
            "| {provider} | {total_urls} | {unique_urls} | {duplicate_urls} | {linkedin_job_urls} | "
            "{greenhouse_urls} | {ashby_urls} | {lever_urls} | {workday_urls} | {smartrecruiters_urls} | "
            "{icims_urls} | {company_career_urls} | {other_ats_urls} | {aggregator_urls} | "
            "{average_urls_per_query:.2f} | {likely_usable_job_urls} |".format(provider=provider, **item)
        )
    lines.extend(
        [
            "",
            "## Comparison",
            "",
            f"- More URLs: {winner(bright, serp, 'total_urls')}",
            f"- More ATS pages: {winner(bright, serp, 'ats_urls')}",
            f"- More LinkedIn jobs: {winner(bright, serp, 'linkedin_job_urls')}",
            f"- Fewer aggregators: {lower_winner(bright, serp, 'aggregator_urls')}",
            f"- More unique jobs/URLs: {winner(bright, serp, 'unique_urls')}",
            "",
            "## Recommendation",
            "",
            recommendation,
            "",
        ]
    )
    Path(output_path).write_text("\n".join(lines), encoding="utf-8")


def provider_stats(results: list[SerpResult]) -> dict[str, dict[str, float | int]]:
    grouped: dict[str, list[SerpResult]] = {}
    for result in results:
        grouped.setdefault(result.provider, []).append(result)
    return {provider: summarize(items) for provider, items in grouped.items()}


def summarize(results: list[SerpResult]) -> dict[str, float | int]:
    normalized_urls = [normalize_url(result.url) for result in results if result.url]
    unique_urls = set(normalized_urls)
    stats = empty_stats()
    stats["total_urls"] = len(normalized_urls)
    stats["unique_urls"] = len(unique_urls)
    stats["duplicate_urls"] = max(0, len(normalized_urls) - len(unique_urls))
    stats["linkedin_job_urls"] = count_platform(results, "LinkedIn")
    stats["greenhouse_urls"] = count_platform(results, "Greenhouse")
    stats["ashby_urls"] = count_platform(results, "Ashby")
    stats["lever_urls"] = count_platform(results, "Lever")
    stats["workday_urls"] = count_platform(results, "Workday")
    stats["smartrecruiters_urls"] = count_platform(results, "SmartRecruiters")
    stats["icims_urls"] = count_platform(results, "iCIMS")
    stats["company_career_urls"] = count_platform(results, "Company Career Page")
    stats["other_ats_urls"] = count_platform(results, "Other ATS")
    stats["aggregator_urls"] = count_platform(results, "Aggregator")
    stats["ats_urls"] = (
        stats["greenhouse_urls"]
        + stats["ashby_urls"]
        + stats["lever_urls"]
        + stats["workday_urls"]
        + stats["smartrecruiters_urls"]
        + stats["icims_urls"]
        + stats["other_ats_urls"]
    )
    stats["likely_usable_job_urls"] = sum(1 for result in results if result.is_job_url)
    stats["average_urls_per_query"] = stats["total_urls"] / len(QUERIES) if QUERIES else 0.0
    return stats


def empty_stats() -> dict[str, float | int]:
    return {
        "total_urls": 0,
        "unique_urls": 0,
        "duplicate_urls": 0,
        "linkedin_job_urls": 0,
        "greenhouse_urls": 0,
        "ashby_urls": 0,
        "lever_urls": 0,
        "workday_urls": 0,
        "smartrecruiters_urls": 0,
        "icims_urls": 0,
        "company_career_urls": 0,
        "other_ats_urls": 0,
        "aggregator_urls": 0,
        "ats_urls": 0,
        "likely_usable_job_urls": 0,
        "average_urls_per_query": 0.0,
    }


def count_platform(results: list[SerpResult], platform: str) -> int:
    return sum(1 for result in results if result.platform == platform)


def winner(bright: dict[str, float | int], serp: dict[str, float | int], key: str) -> str:
    if bright[key] > serp[key]:
        return "Bright Data SERP"
    if serp[key] > bright[key]:
        return "SerpAPI"
    return "Tie"


def lower_winner(bright: dict[str, float | int], serp: dict[str, float | int], key: str) -> str:
    if bright[key] < serp[key]:
        return "Bright Data SERP"
    if serp[key] < bright[key]:
        return "SerpAPI"
    return "Tie"


def recommend_provider(bright: dict[str, float | int], serp: dict[str, float | int]) -> str:
    bright_quality = bright["unique_urls"] + bright["ats_urls"] + bright["linkedin_job_urls"] - bright["aggregator_urls"]
    serp_quality = serp["unique_urls"] + serp["ats_urls"] + serp["linkedin_job_urls"] - serp["aggregator_urls"]
    if bright_quality >= serp_quality * 1.25 and bright["likely_usable_job_urls"] > serp["likely_usable_job_urls"]:
        return "**Replace SerpAPI** for discovery if this pattern holds in a larger capped test."
    if serp_quality >= bright_quality * 1.25 and serp["likely_usable_job_urls"] > bright["likely_usable_job_urls"]:
        return "**Keep SerpAPI** as the primary discovery provider; Bright Data did not outperform it in this smoke test."
    return "**Use both together**. The providers appear complementary enough that deduping across both is likely better than replacing one."


def detect_platform(url: str) -> str:
    domain = normalize_domain(url)
    lowered_url = url.lower()
    if "linkedin.com" in domain and "/jobs/view" in lowered_url:
        return "LinkedIn"
    if "greenhouse.io" in domain:
        return "Greenhouse"
    if "ashbyhq.com" in domain:
        return "Ashby"
    if "lever.co" in domain:
        return "Lever"
    if "myworkdayjobs.com" in domain:
        return "Workday"
    if "smartrecruiters.com" in domain:
        return "SmartRecruiters"
    if "icims.com" in domain:
        return "iCIMS"
    if any(domain == ats or domain.endswith(f".{ats}") for ats in OTHER_ATS_DOMAINS):
        return "Other ATS"
    if is_bad_aggregator(domain):
        return "Aggregator"
    if any(token in lowered_url for token in ["/careers", "/jobs", "/job/", "/openings", "/positions"]):
        return "Company Career Page"
    return "Unknown"


def is_likely_job_url(url: str, platform: str) -> bool:
    if platform in {"LinkedIn", "Greenhouse", "Ashby", "Lever", "Workday", "SmartRecruiters", "iCIMS"}:
        return True
    lowered = url.lower()
    return any(token in lowered for token in ["/careers", "/jobs", "/job/", "/openings", "/positions"])


def is_bad_aggregator(domain: str) -> bool:
    return any(domain == bad or domain.endswith(f".{bad}") for bad in BAD_AGGREGATOR_DOMAINS)


def normalize_domain(url: str) -> str:
    parsed = urlparse(url)
    domain = parsed.netloc.lower()
    if not domain and parsed.path:
        domain = urlparse(f"https://{url}").netloc.lower()
    return domain.removeprefix("www.")


def normalize_url(url: str) -> str:
    parsed = urlparse(url)
    scheme = parsed.scheme.lower() or "https"
    domain = parsed.netloc.lower().removeprefix("www.")
    path = parsed.path.rstrip("/")
    return f"{scheme}://{domain}{path}"


def first_text(*values: object) -> str:
    for value in values:
        if value is None:
            continue
        text = str(value).strip()
        if text:
            return " ".join(text.split())
    return ""


def first_env(env: dict[str, str], *keys: str) -> str:
    for key in keys:
        if env_key_loaded(env, key):
            return env[key].strip()
    return ""


if __name__ == "__main__":
    raise SystemExit(main())
