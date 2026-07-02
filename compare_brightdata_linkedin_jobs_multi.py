from __future__ import annotations

import argparse
import csv
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import urlparse, urlunparse

import requests

from compare_brightdata_linkedin_jobs import (
    DATASET_ID,
    SCRAPE_ENDPOINT,
    cost_text,
    fetch_snapshot,
    first_text,
    parse_records,
)
from job_collector.config import load_env
from job_collector.filters import infer_employment_type, infer_work_mode
from job_collector.matcher import match_jobs
from job_collector.models import JobPosting
from job_collector.resume import load_resume_profiles
from job_collector.utils import normalize_space, parse_datetime


QUERIES = [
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

CSV_COLUMNS = [
    "Search Keyword",
    "Job Title",
    "Company",
    "Location",
    "Posted Date",
    "Employment Type",
    "Seniority",
    "LinkedIn URL",
    "Apply Link",
    "Summary",
    "Raw Status",
]

TITLE_TARGET_RE = re.compile(
    r"\b(front[\s-]?end|frontend|react|ui engineer|ui developer|javascript|typescript|software engineer.*\b(frontend|front[\s-]?end|web|ui|react)|web engineer|web developer)\b",
    re.I,
)
STAFFING_RE = re.compile(
    r"\b("
    r"staffing|recruit(?:ing|ment)?|talent|hire feed|fetchjobs|quik hire|"
    r"tsr consulting|ptr global|motion recruitment|randstad|kforce|teksystems|"
    r"insight global|collabera|kavaliro|judge group|bcforward|akkodis|experis|"
    r"brooksource|piper companies|eliassen|beacon hill|robert half|creative circle|"
    r"genesis10|infotech|staffing llc"
    r")\b",
    re.I,
)
NOISE_RE = re.compile(
    r"\b(senior|sr\.?|mid-senior|staff|principal|lead|manager|director|architect|wordpress|shopify|crm|salesforce|php|drupal|aem|clearance|c2c)\b",
    re.I,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate Bright Data LinkedIn Jobs API across 10 role queries.")
    parser.add_argument("--output", default="brightdata_linkedin_jobs_multi_test.csv")
    parser.add_argument("--summary", default="brightdata_linkedin_jobs_multi_summary.md")
    parser.add_argument("--timeout", type=int, default=120)
    parser.add_argument("--poll-seconds", type=int, default=300)
    parser.add_argument("--snapshot-id", help="Download an existing Bright Data snapshot without submitting a new query.")
    args = parser.parse_args()

    env = load_env(".env")
    api_key = env.get("BRIGHTDATA_API_KEY", "").strip()
    if not api_key:
        write_csv([], args.output)
        Path(args.summary).write_text("# Bright Data LinkedIn Jobs Multi-Query Evaluation\n\nMissing BRIGHTDATA_API_KEY.\n", encoding="utf-8")
        print("API access failure: BRIGHTDATA_API_KEY is not set.")
        return 1

    try:
        if args.snapshot_id:
            records, raw_status, headers = fetch_snapshot(api_key, args.snapshot_id, args.timeout, args.poll_seconds)
            raw_status = f"existing_snapshot:{raw_status}:{args.snapshot_id}"
        else:
            records, raw_status, headers = run_multi_query(api_key, args.timeout, args.poll_seconds)
        access_ok = True
    except requests.HTTPError as exc:
        records = []
        access_ok = False
        headers = {}
        raw_status = f"HTTP {exc.response.status_code}: {exc.response.text}" if exc.response is not None else str(exc)
    except Exception as exc:
        records = []
        access_ok = False
        headers = {}
        raw_status = str(exc)

    write_csv([to_csv_row(record, raw_status) for record in records], args.output)
    metrics = build_metrics(records)
    write_summary(metrics, raw_status, headers, access_ok, args.summary)
    print_report(metrics, raw_status, headers, access_ok)
    print(f"CSV: {args.output}")
    print(f"Summary: {args.summary}")
    return 0 if access_ok else 1


def run_multi_query(api_key: str, timeout: int, poll_seconds: int) -> tuple[list[dict[str, Any]], str, dict[str, str]]:
    payload = {
        "input": [
            {
                "keyword": query,
                "location": "United States",
                "country": "US",
                "time_range": "Past 24 hours",
                "selective_search": True,
            }
            for query in QUERIES
        ]
    }
    response = requests.post(
        SCRAPE_ENDPOINT,
        params={
            "dataset_id": DATASET_ID,
            "type": "discover_new",
            "discover_by": "keyword",
            "include_errors": "true",
        },
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json=payload,
        timeout=timeout,
    )
    response.raise_for_status()
    headers = dict(response.headers)
    records, status = parse_records(response.text)
    if status in {"immediate_object", "immediate_data_rows"} and records:
        snapshot_id = first_text(records[0].get("snapshot_id"), records[0].get("snapshot"), records[0].get("id"))
        if snapshot_id:
            snapshot_records, snapshot_status, snapshot_headers = fetch_snapshot(api_key, snapshot_id, timeout, poll_seconds)
            headers.update(snapshot_headers)
            return snapshot_records, f"snapshot:{snapshot_status}:{snapshot_id}", headers
    return records, status, headers


def build_metrics(records: list[dict[str, Any]]) -> dict[str, Any]:
    urls = [normalize_url(first_text(row.get("url"))) for row in records if first_text(row.get("url"))]
    unique_urls = sorted(set(urls))
    duplicate_count = max(0, len(urls) - len(unique_urls))
    deduped = dedupe_records(records)
    companies = Counter(first_text(row.get("company_name")) or "Unknown" for row in deduped)
    title_dist = Counter(normalize_title(first_text(row.get("job_title"))) or "Unknown" for row in deduped)
    staffing = [row for row in deduped if is_staffing(row)]
    noise = [row for row in deduped if is_obvious_noise(row)]
    frontend_software = [row for row in deduped if is_frontend_or_software(row)]
    match_results = estimate_match_results(deduped)
    apply_maybe = [match for match in match_results if match.decision in {"Apply", "Maybe"}]
    apply_count = sum(1 for match in match_results if match.decision == "Apply")
    maybe_count = sum(1 for match in match_results if match.decision == "Maybe")
    skip_count = sum(1 for match in match_results if match.decision == "Skip")
    return {
        "total_records": len(records),
        "unique_linkedin_urls": len(unique_urls),
        "duplicate_urls": duplicate_count,
        "jobs_with_posted_dates": sum(1 for row in records if first_text(row.get("job_posted_date"), row.get("job_posted_time"))),
        "jobs_with_apply_links": sum(1 for row in records if first_text(row.get("apply_link"))),
        "deduped_records": len(deduped),
        "top_companies": companies.most_common(15),
        "title_distribution": title_dist.most_common(20),
        "staffing_jobs": len(staffing),
        "staffing_examples": staffing[:10],
        "noise_jobs": len(noise),
        "noise_examples": noise[:10],
        "estimated_usable_after_dedupe": len([row for row in deduped if not is_obvious_noise(row)]),
        "estimated_frontend_software_jobs": len(frontend_software),
        "estimated_matcher_survivors": len(apply_maybe),
        "estimated_apply": apply_count,
        "estimated_maybe": maybe_count,
        "estimated_skip": skip_count,
        "production_estimate": production_estimate(len(apply_maybe), len(frontend_software), len(deduped)),
    }


def estimate_match_results(records: list[dict[str, Any]]):
    resumes = load_resume_profiles()
    jobs: list[JobPosting] = []
    for row in records:
        title = first_text(row.get("job_title"))
        company = first_text(row.get("company_name"))
        url = first_text(row.get("url"), row.get("apply_link"))
        if not title or not company or not url:
            continue
        summary = first_text(row.get("job_summary"))
        location = first_text(row.get("job_location"), "United States")
        employment_text = " ".join([first_text(row.get("job_employment_type")), summary])
        jobs.append(
            JobPosting(
                company=company,
                title=title,
                location=location,
                work_mode=infer_work_mode(location, summary),
                employment_type=infer_employment_type(employment_text),
                posted_at=parse_datetime(first_text(row.get("job_posted_date"), row.get("job_posted_time"))),
                source="BrightData:LinkedInJobs",
                apply_link=url,
                description=summary,
                source_quality="Medium-High",
            )
        )
    return match_jobs(jobs, resumes)


def production_estimate(matcher_survivors: int, frontend_software: int, deduped_count: int) -> str:
    if matcher_survivors >= 70:
        return (
            "Yes, LinkedIn alone produced enough estimated Apply/Maybe candidates in this sample. "
            "Direct ATS sources would mainly improve direct-apply coverage and dedupe confidence."
        )
    if matcher_survivors >= 35 and frontend_software >= 50:
        return (
            "Likely yes when combined with Greenhouse/Ashby/Lever/Workday/SmartRecruiters/iCIMS, "
            "assuming direct ATS sources contribute 25-35 additional Apply/Maybe jobs after dedupe."
        )
    if matcher_survivors >= 20 and deduped_count >= 50:
        return (
            "Possible but not proven. LinkedIn adds meaningful volume, but the combined production pipeline "
            "would still need strong ATS parsing and dedupe to reach 70 high-quality jobs daily."
        )
    return (
        "No, not based on this observed sample. LinkedIn volume or matcher-survivor count is too low to "
        "support a 70-job daily target without additional high-yield sources."
    )


def write_summary(metrics: dict[str, Any], raw_status: str, headers: dict[str, str], access_ok: bool, output_path: str | Path) -> None:
    lines = [
        "# Bright Data LinkedIn Jobs Multi-Query Evaluation",
        "",
        "Evaluation only. The production collector, scoring, resume matcher, memory, jobs.csv, and jobs.html were not modified.",
        "",
        f"API access: {'success' if access_ok else 'failure'}",
        f"Raw status: `{raw_status}`",
        f"Queries submitted: {len(QUERIES)}",
        f"Credits/cost returned: `{cost_text(headers)}`",
        "",
        "## Metrics",
        "",
        f"- Total records returned: {metrics['total_records']}",
        f"- Unique LinkedIn job URLs: {metrics['unique_linkedin_urls']}",
        f"- Duplicate URLs: {metrics['duplicate_urls']}",
        f"- Jobs with posted dates: {metrics['jobs_with_posted_dates']}",
        f"- Jobs with apply links: {metrics['jobs_with_apply_links']}",
        f"- Staffing/agency jobs: {metrics['staffing_jobs']}",
        f"- Obvious junk/noise: {metrics['noise_jobs']}",
        f"- Estimated usable jobs after dedupe: {metrics['estimated_usable_after_dedupe']}",
        f"- Estimated frontend/software jobs: {metrics['estimated_frontend_software_jobs']}",
        f"- Estimated current matcher survivors: {metrics['estimated_matcher_survivors']} "
        f"(Apply {metrics['estimated_apply']}, Maybe {metrics['estimated_maybe']}, Skip {metrics['estimated_skip']})",
        "",
        "## Top Companies",
        "",
        *[f"- {company}: {count}" for company, count in metrics["top_companies"]],
        "",
        "## Title Distribution",
        "",
        *[f"- {title}: {count}" for title, count in metrics["title_distribution"]],
        "",
        "## Staffing / Agency Examples",
        "",
        *[f"- {first_text(row.get('company_name'))} | {first_text(row.get('job_title'))}" for row in metrics["staffing_examples"]],
        "",
        "## Obvious Noise Examples",
        "",
        *[f"- {first_text(row.get('company_name'))} | {first_text(row.get('job_title'))}" for row in metrics["noise_examples"]],
        "",
        "## Production Estimate",
        "",
        metrics["production_estimate"],
        "",
    ]
    Path(output_path).write_text("\n".join(lines), encoding="utf-8")


def print_report(metrics: dict[str, Any], raw_status: str, headers: dict[str, str], access_ok: bool) -> None:
    print(f"API access success/failure: {'success' if access_ok else 'failure'}")
    print(f"raw status: {raw_status}")
    print(f"queries submitted: {len(QUERIES)}")
    print(f"total records returned: {metrics['total_records']}")
    print(f"unique LinkedIn job URLs: {metrics['unique_linkedin_urls']}")
    print(f"duplicate URLs: {metrics['duplicate_urls']}")
    print(f"jobs with posted dates: {metrics['jobs_with_posted_dates']}")
    print(f"jobs with apply links: {metrics['jobs_with_apply_links']}")
    print(f"staffing/agency jobs: {metrics['staffing_jobs']}")
    print(f"obvious junk/noise: {metrics['noise_jobs']}")
    print(f"estimated usable jobs after dedupe: {metrics['estimated_usable_after_dedupe']}")
    print(f"estimated frontend/software jobs: {metrics['estimated_frontend_software_jobs']}")
    print(
        "estimated jobs that would survive current resume matcher: "
        f"{metrics['estimated_matcher_survivors']} "
        f"(Apply {metrics['estimated_apply']}, Maybe {metrics['estimated_maybe']}, Skip {metrics['estimated_skip']})"
    )
    print("top companies:")
    for company, count in metrics["top_companies"][:10]:
        print(f"  {company}: {count}")
    print("title distribution:")
    for title, count in metrics["title_distribution"][:10]:
        print(f"  {title}: {count}")
    print(f"credits/cost if returned: {cost_text(headers)}")
    print(f"production estimate: {metrics['production_estimate']}")


def write_csv(rows: list[dict[str, str]], output_path: str | Path) -> None:
    with Path(output_path).open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)


def to_csv_row(row: dict[str, Any], raw_status: str) -> dict[str, str]:
    return {
        "Search Keyword": first_text(row.get("keyword"), row.get("search_keyword")),
        "Job Title": first_text(row.get("job_title")),
        "Company": first_text(row.get("company_name")),
        "Location": first_text(row.get("job_location")),
        "Posted Date": first_text(row.get("job_posted_date"), row.get("job_posted_time")),
        "Employment Type": first_text(row.get("job_employment_type")),
        "Seniority": first_text(row.get("job_seniority_level")),
        "LinkedIn URL": first_text(row.get("url")),
        "Apply Link": first_text(row.get("apply_link")),
        "Summary": first_text(row.get("job_summary"))[:1000],
        "Raw Status": raw_status,
    }


def dedupe_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    deduped: list[dict[str, Any]] = []
    for row in records:
        key = normalize_url(first_text(row.get("url"))) or "|".join(
            [
                normalize_space(first_text(row.get("company_name"))).lower(),
                normalize_space(first_text(row.get("job_title"))).lower(),
                normalize_space(first_text(row.get("job_location"))).lower(),
            ]
        )
        if not key or key in seen:
            continue
        seen.add(key)
        deduped.append(row)
    return deduped


def normalize_url(url: str) -> str:
    parsed = urlparse(url)
    if not parsed.scheme or not parsed.netloc:
        return normalize_space(url).lower()
    return urlunparse((parsed.scheme.lower(), parsed.netloc.lower().removeprefix("www."), parsed.path.rstrip("/"), "", "", ""))


def normalize_title(title: str) -> str:
    value = normalize_space(title)
    value = re.sub(r"\s*\([^)]*\)", "", value)
    value = re.sub(r"\b(remote|hybrid|onsite|contract|w2)\b", "", value, flags=re.I)
    return normalize_space(value)


def is_staffing(row: dict[str, Any]) -> bool:
    text = f"{first_text(row.get('company_name'))} {first_text(row.get('job_summary'))[:300]}"
    return bool(STAFFING_RE.search(text))


def is_obvious_noise(row: dict[str, Any]) -> bool:
    title = first_text(row.get("job_title"))
    if not is_frontend_or_software(row):
        return True
    return bool(NOISE_RE.search(title))


def is_frontend_or_software(row: dict[str, Any]) -> bool:
    title = first_text(row.get("job_title"))
    return bool(TITLE_TARGET_RE.search(title))


if __name__ == "__main__":
    raise SystemExit(main())
