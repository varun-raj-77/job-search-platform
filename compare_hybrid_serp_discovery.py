from __future__ import annotations

import argparse
import csv
import logging
from pathlib import Path

from job_collector.config import env_key_loaded, load_startup_env

from compare_brightdata_serp import (
    CSV_COLUMNS,
    SerpResult,
    count_platform,
    empty_stats,
    fetch_brightdata_serp,
    fetch_serpapi,
    normalize_url,
    write_csv,
)


ROLES = [
    "Frontend Developer",
    "Frontend Engineer",
    "React Developer",
    "React Engineer",
    "UI Developer",
    "UI Engineer",
    "JavaScript Developer",
    "TypeScript Developer",
    "Software Engineer Frontend",
    "Software Engineer I",
]

SOURCE_DOMAINS = [
    ("LinkedIn", "linkedin.com/jobs/view"),
    ("Greenhouse", "greenhouse.io"),
    ("Ashby", "ashbyhq.com"),
    ("Lever", "lever.co"),
    ("Workday", "myworkdayjobs.com"),
    ("SmartRecruiters", "smartrecruiters.com"),
    ("iCIMS", "icims.com"),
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
]


def main() -> int:
    parser = argparse.ArgumentParser(description="Hybrid Bright Data + SerpAPI discovery evaluation.")
    parser.add_argument("--queries", type=int, default=50)
    parser.add_argument("--output", default="hybrid_serp_discovery_test.csv")
    parser.add_argument("--summary", default="hybrid_serp_summary.md")
    parser.add_argument("--brightdata-endpoint", default="https://api.brightdata.com/request")
    parser.add_argument("--serpapi-endpoint", default="")
    parser.add_argument("--from-csv", help="Regenerate the markdown summary from an existing CSV without API calls.")
    parser.add_argument("--timeout", type=int, default=30)
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    logger = logging.getLogger("hybrid_serp_discovery")

    if args.from_csv:
        rows = read_csv_results(args.from_csv)
        queries = sorted({row.query for row in rows})
        write_hybrid_summary(rows, queries, args.summary)
        print_console_summary(rows)
        print(f"CSV: {args.from_csv}")
        print(f"Summary: {args.summary}")
        return 0

    env = load_startup_env(".env")
    brightdata_key = first_env(env, "BRIGHTDATA_API_KEY", "BRIGHT_DATA_API_KEY")
    brightdata_zone = first_env(env, "BRIGHTDATA_SERP_ZONE", "BRIGHTDATA_SERP_API_ZONE", "BRIGHT_DATA_SERP_ZONE")
    serpapi_key = first_env(env, "SERPAPI_API_KEY")
    serpapi_endpoint = args.serpapi_endpoint or env.get("SERPAPI_ENDPOINT", "https://serpapi.com/search.json").strip()

    logger.info("BRIGHTDATA_API_KEY loaded: %s", "yes" if brightdata_key else "no")
    logger.info("Bright Data SERP zone loaded: %s", "yes" if brightdata_zone else "no")
    logger.info("SERPAPI_API_KEY loaded: %s", "yes" if serpapi_key else "no")

    if not brightdata_key or not brightdata_zone or not serpapi_key:
        write_csv([], args.output)
        Path(args.summary).write_text(
            "# Hybrid SERP Discovery Test\n\nSkipped because Bright Data and/or SerpAPI credentials are missing.\n",
            encoding="utf-8",
        )
        print("Hybrid SERP test skipped: missing Bright Data and/or SerpAPI credentials.")
        print("No API calls were made.")
        return 0

    queries = build_queries(args.queries)
    results: list[SerpResult] = []
    for index, query in enumerate(queries, start=1):
        logger.info("Query %s/%s: %s", index, len(queries), query)
        results.extend(fetch_brightdata_serp(args.brightdata_endpoint, brightdata_key, brightdata_zone, query, args.timeout))
        results.extend(fetch_serpapi(serpapi_endpoint, serpapi_key, query, args.timeout))

    write_csv(results, args.output)
    write_hybrid_summary(results, queries, args.summary)
    print_console_summary(results)
    print(f"CSV: {args.output}")
    print(f"Summary: {args.summary}")
    return 0


def build_queries(limit: int) -> list[str]:
    queries: list[str] = []
    seen: set[str] = set()
    for location_index, location in enumerate(LOCATIONS):
        for role_index, role in enumerate(ROLES):
            source_name, domain = SOURCE_DOMAINS[(location_index + role_index) % len(SOURCE_DOMAINS)]
            query = f'site:{domain} "{role}" "{location}"'
            if query not in seen:
                seen.add(query)
                queries.append(query)
            if len(queries) >= limit:
                return queries
    for source_name, domain in SOURCE_DOMAINS:
        for role in ROLES:
            for location in LOCATIONS:
                query = f'site:{domain} "{role}" "{location}"'
                if query not in seen:
                    seen.add(query)
                    queries.append(query)
                if len(queries) >= limit:
                    return queries
    return queries


def write_hybrid_summary(results: list[SerpResult], queries: list[str], output_path: str | Path) -> None:
    summary = summarize_hybrid(results)
    provider_summary = summarize_by_provider(results)
    recommendation_text = recommendation(summary)
    lines = [
        "# Hybrid SERP Discovery Test",
        "",
        "Evaluation only. The main collector, scoring, memory, and jobs.csv were not modified.",
        "",
        f"Queries run: {len(queries)}",
        f"Provider calls: {len(queries) * 2}",
        "",
        "## Overall Results",
        "",
        f"- Total URLs: {summary['total_urls']}",
        f"- Unique URLs: {summary['unique_urls']}",
        f"- Duplicate URLs: {summary['duplicate_urls']}",
        f"- Bright-only: {summary['bright_only']}",
        f"- SerpAPI-only: {summary['serpapi_only']}",
        f"- Overlap: {summary['overlap']}",
        f"- LinkedIn count: {summary['linkedin_count']}",
        f"- ATS count: {summary['ats_count']}",
        f"- Workday/SmartRecruiters/iCIMS count: {summary['workday_smartrecruiters_icims_count']}",
        f"- Estimated usable job URLs: {summary['estimated_usable_job_urls']}",
        "",
        "## Provider Breakdown",
        "",
        "| Provider | Total URLs | Unique URLs | LinkedIn | ATS | Aggregators | Estimated Usable |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for provider in ["Bright Data SERP", "SerpAPI"]:
        item = provider_summary.get(provider, empty_stats())
        lines.append(
            "| {provider} | {total_urls} | {unique_urls} | {linkedin_job_urls} | {ats_urls} | "
            "{aggregator_urls} | {likely_usable_job_urls} |".format(provider=provider, **item)
        )
    lines.extend(
        [
            "",
            "## Recommendation",
            "",
            recommendation_text,
            "",
            "## Query Set",
            "",
            *[f"- `{query}`" for query in queries],
            "",
        ]
    )
    Path(output_path).write_text("\n".join(lines), encoding="utf-8")


def summarize_hybrid(results: list[SerpResult]) -> dict[str, int]:
    bright_urls = provider_url_set(results, "Bright Data SERP")
    serpapi_urls = provider_url_set(results, "SerpAPI")
    all_urls = [normalize_url(result.url) for result in results if result.url]
    unique_urls = set(all_urls)
    ats_platforms = {"Greenhouse", "Ashby", "Lever", "Workday", "SmartRecruiters", "iCIMS", "Other ATS"}
    return {
        "total_urls": len(all_urls),
        "unique_urls": len(unique_urls),
        "duplicate_urls": max(0, len(all_urls) - len(unique_urls)),
        "bright_only": len(bright_urls - serpapi_urls),
        "serpapi_only": len(serpapi_urls - bright_urls),
        "overlap": len(bright_urls & serpapi_urls),
        "linkedin_count": count_unique_platform(results, "LinkedIn"),
        "ats_count": count_unique_platforms(results, ats_platforms),
        "workday_smartrecruiters_icims_count": count_unique_platforms(results, {"Workday", "SmartRecruiters", "iCIMS"}),
        "estimated_usable_job_urls": len({normalize_url(result.url) for result in results if result.is_job_url}),
    }


def summarize_by_provider(results: list[SerpResult]) -> dict[str, dict[str, int | float]]:
    grouped: dict[str, list[SerpResult]] = {}
    for result in results:
        grouped.setdefault(result.provider, []).append(result)
    summaries: dict[str, dict[str, int | float]] = {}
    for provider, items in grouped.items():
        urls = [normalize_url(result.url) for result in items if result.url]
        stats = empty_stats()
        stats["total_urls"] = len(urls)
        stats["unique_urls"] = len(set(urls))
        stats["duplicate_urls"] = max(0, len(urls) - len(set(urls)))
        stats["linkedin_job_urls"] = count_unique_platform(items, "LinkedIn")
        stats["greenhouse_urls"] = count_unique_platform(items, "Greenhouse")
        stats["ashby_urls"] = count_unique_platform(items, "Ashby")
        stats["lever_urls"] = count_unique_platform(items, "Lever")
        stats["workday_urls"] = count_unique_platform(items, "Workday")
        stats["smartrecruiters_urls"] = count_unique_platform(items, "SmartRecruiters")
        stats["icims_urls"] = count_unique_platform(items, "iCIMS")
        stats["other_ats_urls"] = count_unique_platform(items, "Other ATS")
        stats["aggregator_urls"] = count_platform(items, "Aggregator")
        stats["ats_urls"] = (
            stats["greenhouse_urls"]
            + stats["ashby_urls"]
            + stats["lever_urls"]
            + stats["workday_urls"]
            + stats["smartrecruiters_urls"]
            + stats["icims_urls"]
            + stats["other_ats_urls"]
        )
        stats["likely_usable_job_urls"] = len({normalize_url(result.url) for result in items if result.is_job_url})
        summaries[provider] = stats
    return summaries


def print_console_summary(results: list[SerpResult]) -> None:
    summary = summarize_hybrid(results)
    print(f"total URLs: {summary['total_urls']}")
    print(f"unique URLs: {summary['unique_urls']}")
    print(f"Bright-only: {summary['bright_only']}")
    print(f"SerpAPI-only: {summary['serpapi_only']}")
    print(f"overlap: {summary['overlap']}")
    print(f"LinkedIn count: {summary['linkedin_count']}")
    print(f"ATS count: {summary['ats_count']}")
    print(f"Workday/SmartRecruiters/iCIMS count: {summary['workday_smartrecruiters_icims_count']}")
    print(f"estimated usable job URLs: {summary['estimated_usable_job_urls']}")
    print(f"recommendation: {recommendation(summary)}")


def recommendation(summary: dict[str, int]) -> str:
    unique_gain = summary["bright_only"] + summary["serpapi_only"]
    if summary["unique_urls"] >= 150 and unique_gain >= 40 and summary["estimated_usable_job_urls"] >= 100:
        return "**Integrate hybrid**. The combined pool is large enough and the providers add meaningful non-overlapping URLs."
    if unique_gain >= 30 and summary["estimated_usable_job_urls"] >= 60:
        return "**Integrate hybrid behind a config flag**. The combined pool is meaningfully larger, but should still be filtered by the existing quality pipeline."
    return "**Not worth integrating yet**. The combined pool did not produce enough unique usable URLs in this capped test."


def provider_url_set(results: list[SerpResult], provider: str) -> set[str]:
    return {normalize_url(result.url) for result in results if result.provider == provider and result.url}


def count_unique_platform(results: list[SerpResult], platform: str) -> int:
    return len({normalize_url(result.url) for result in results if result.platform == platform and result.url})


def count_unique_platforms(results: list[SerpResult], platforms: set[str]) -> int:
    return len({normalize_url(result.url) for result in results if result.platform in platforms and result.url})


def first_env(env: dict[str, str], *keys: str) -> str:
    for key in keys:
        if env_key_loaded(env, key):
            return env[key].strip()
    return ""


def read_csv_results(path: str | Path) -> list[SerpResult]:
    rows: list[SerpResult] = []
    with Path(path).open("r", newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        for item in reader:
            rows.append(
                SerpResult(
                    provider=item.get("Provider", ""),
                    query=item.get("Query", ""),
                    title=item.get("Title", ""),
                    url=item.get("URL", ""),
                    snippet=item.get("Snippet", ""),
                )
            )
    return rows


if __name__ == "__main__":
    raise SystemExit(main())
