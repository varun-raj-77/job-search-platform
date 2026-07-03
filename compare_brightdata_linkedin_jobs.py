from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
from typing import Any

import requests

from job_collector.brightdata_linkedin_client import (
    DATASET_ID,
    SCRAPE_ENDPOINT,
    fetch_linkedin_jobs_snapshot,
    parse_records as shared_parse_records,
    submit_linkedin_jobs_snapshot,
)
from job_collector.config import load_env


CSV_COLUMNS = [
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


def main() -> int:
    parser = argparse.ArgumentParser(description="Smoke-test Bright Data LinkedIn Jobs API access.")
    parser.add_argument("--output", default="brightdata_linkedin_jobs_test.csv")
    parser.add_argument("--timeout", type=int, default=60)
    parser.add_argument("--poll-seconds", type=int, default=90)
    parser.add_argument("--diagnostic", action="store_true", help="Print endpoint, sanitized payload, and full error body.")
    args = parser.parse_args()

    env = load_env(".env")
    api_key = env.get("BRIGHTDATA_API_KEY", "").strip()
    if not api_key:
        write_csv([], args.output)
        print("API access failure: BRIGHTDATA_API_KEY is not set.")
        print("jobs returned: 0")
        print(f"CSV: {args.output}")
        return 1

    response_headers: dict[str, str] = {}
    raw_status = "unknown"
    try:
        rows, raw_status, response_headers = run_one_query(api_key, args.timeout, args.poll_seconds, diagnostic=args.diagnostic)
        access_ok = True
    except requests.HTTPError as exc:
        rows = []
        access_ok = False
        raw_status = (
            f"HTTP {exc.response.status_code}: {safe_text(exc.response.text)}"
            if exc.response is not None
            else str(exc)
        )
    except Exception as exc:
        rows = []
        access_ok = False
        raw_status = str(exc)

    write_csv([to_csv_row(row, raw_status) for row in rows[:10]], args.output)
    print(f"API access success/failure: {'success' if access_ok else 'failure'}")
    print(f"raw status: {raw_status}")
    print(f"records parsed: {len(rows)}")
    print(f"jobs returned: {len(rows)}")
    print(f"jobs with posted date: {sum(1 for row in rows if first_text(row.get('job_posted_date'), row.get('job_posted_time')))}")
    print(f"jobs with apply link: {sum(1 for row in rows if first_text(row.get('apply_link')))}")
    print("first 10 titles/companies:")
    for index, row in enumerate(rows[:10], start=1):
        print(f"  {index}. {first_text(row.get('job_title'))} - {first_text(row.get('company_name'))}")
    print(f"credits/cost if returned: {cost_text(response_headers)}")
    print(f"CSV: {args.output}")
    return 0 if access_ok else 1


def run_one_query(
    api_key: str,
    timeout: int,
    poll_seconds: int,
    *,
    diagnostic: bool = False,
) -> tuple[list[dict[str, Any]], str, dict[str, str]]:
    if diagnostic:
        endpoint = (
            f"{SCRAPE_ENDPOINT}?dataset_id={DATASET_ID}"
            "&type=discover_new&discover_by=keyword&include_errors=true"
        )
        print(f"request endpoint used: {endpoint}")
        print("request payload without API key:")
        print(
            json.dumps(
                {
                    "input": [
                        {
                            "keyword": "Frontend Developer",
                            "location": "United States",
                            "country": "US",
                            "time_range": "Past 24 hours",
                            "selective_search": True,
                        }
                    ]
                },
                indent=2,
            )
        )
        print("required fields according to docs:")
        print("- Query params: dataset_id=gd_lpfll7v5hcqtkxl6l, type=discover_new, discover_by=keyword")
        print("- Body: input array; location is marked required; keyword/country/time_range/job_type/experience_level/remote/company/selective_search/location_radius are supported fields")
        print('likely 400 field before response body: time_range="Past 24 hours" is not shown in the docs example; docs example uses "Past month"')

    result = submit_linkedin_jobs_snapshot(
        api_key=api_key,
        dataset_id=DATASET_ID,
        queries=["Frontend Developer"],
        time_range="Past 24 hours",
        request_timeout_seconds=timeout,
        snapshot_timeout_seconds=poll_seconds,
        poll_interval_seconds=5,
    )
    return result.rows, result.raw_status, result.headers


def fetch_snapshot(api_key: str, snapshot_id: str, timeout: int, poll_seconds: int) -> tuple[list[dict[str, Any]], str, dict[str, str]]:
    result = fetch_linkedin_jobs_snapshot(
        api_key=api_key,
        snapshot_id=snapshot_id,
        request_timeout_seconds=timeout,
        snapshot_timeout_seconds=poll_seconds,
        poll_interval_seconds=5,
    )
    return result.rows, result.raw_status, result.headers


def parse_records(text: str) -> tuple[list[dict[str, Any]], str]:
    rows, _parse_mode, status = shared_parse_records(text)
    return rows, status


def to_csv_row(row: dict[str, Any], raw_status: str) -> dict[str, str]:
    return {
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


def write_csv(rows: list[dict[str, str]], output_path: str | Path) -> None:
    with Path(output_path).open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)


def first_text(*values: Any) -> str:
    for value in values:
        if value is None:
            continue
        text = str(value).strip()
        if text:
            return " ".join(text.split())
    return ""


def cost_text(headers: dict[str, str]) -> str:
    interesting = {
        key: value
        for key, value in headers.items()
        if any(token in key.lower() for token in ("cost", "credit", "usage", "price"))
    }
    return json.dumps(interesting, ensure_ascii=True) if interesting else "not returned"


def safe_text(text: str) -> str:
    return " ".join((text or "").split())[:500]


if __name__ == "__main__":
    raise SystemExit(main())
