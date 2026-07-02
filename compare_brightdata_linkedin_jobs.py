from __future__ import annotations

import argparse
import csv
import json
import time
from pathlib import Path
from typing import Any

import requests

from job_collector.config import load_env


DATASET_ID = "gd_lpfll7v5hcqtkxl6l"
SCRAPE_ENDPOINT = "https://api.brightdata.com/datasets/v3/scrape"
PROGRESS_ENDPOINT = "https://api.brightdata.com/datasets/v3/progress/{snapshot_id}"
SNAPSHOT_ENDPOINT = "https://api.brightdata.com/datasets/v3/snapshot/{snapshot_id}"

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
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    payload = {
        "input": [
            {
                "keyword": "Frontend Developer",
                "location": "United States",
                "country": "US",
                "time_range": "Past 24 hours",
                "job_type": "",
                "experience_level": "",
                "remote": "",
                "company": "",
                "selective_search": True,
                "location_radius": "",
            }
        ]
    }
    if diagnostic:
        endpoint = (
            f"{SCRAPE_ENDPOINT}?dataset_id={DATASET_ID}"
            "&type=discover_new&discover_by=keyword&include_errors=true"
        )
        print(f"request endpoint used: {endpoint}")
        print("request payload without API key:")
        print(json.dumps(payload, indent=2))
        print("required fields according to docs:")
        print("- Query params: dataset_id=gd_lpfll7v5hcqtkxl6l, type=discover_new, discover_by=keyword")
        print("- Body: input array; location is marked required; keyword/country/time_range/job_type/experience_level/remote/company/selective_search/location_radius are supported fields")
        print('likely 400 field before response body: time_range="Past 24 hours" is not shown in the docs example; docs example uses "Past month"')

    response = requests.post(
        SCRAPE_ENDPOINT,
        params={
            "dataset_id": DATASET_ID,
            "type": "discover_new",
            "discover_by": "keyword",
            "include_errors": "true",
        },
        headers=headers,
        json=payload,
        timeout=timeout,
    )
    if diagnostic and response.status_code >= 400:
        print("full response body:")
        print(response.text)
    response.raise_for_status()
    headers_seen = dict(response.headers)
    rows, status = parse_records(response.text)
    if status in {"immediate_rows", "ndjson_rows"}:
        return rows, status, headers_seen
    data = rows[0] if rows else None
    if isinstance(data, dict):
        snapshot_id = first_text(data.get("snapshot_id"), data.get("snapshot"), data.get("id"))
        if snapshot_id:
            snapshot_rows, snapshot_status, snapshot_headers = fetch_snapshot(api_key, snapshot_id, timeout, poll_seconds)
            headers_seen.update(snapshot_headers)
            return snapshot_rows, f"snapshot:{snapshot_status}:{snapshot_id}", headers_seen
    return rows, status, headers_seen


def fetch_snapshot(api_key: str, snapshot_id: str, timeout: int, poll_seconds: int) -> tuple[list[dict[str, Any]], str, dict[str, str]]:
    headers = {"Authorization": f"Bearer {api_key}"}
    deadline = time.time() + poll_seconds
    last_status = "unknown"
    headers_seen: dict[str, str] = {}
    ready = False
    while time.time() < deadline:
        progress_response = requests.get(PROGRESS_ENDPOINT.format(snapshot_id=snapshot_id), headers=headers, timeout=timeout)
        progress_response.raise_for_status()
        headers_seen.update(dict(progress_response.headers))
        progress = progress_response.json()
        last_status = first_text(
            progress.get("status") if isinstance(progress, dict) else "",
            progress.get("state") if isinstance(progress, dict) else "",
        )
        if last_status.lower() in {"ready", "done", "completed", "success"}:
            ready = True
            break
        if last_status.lower() in {"failed", "error", "canceled", "cancelled"}:
            return [], last_status, headers_seen
        time.sleep(5)

    if not ready:
        return [], f"{last_status}:not_ready", headers_seen

    snapshot_response = requests.get(
        SNAPSHOT_ENDPOINT.format(snapshot_id=snapshot_id),
        params={"format": "json"},
        headers=headers,
        timeout=timeout,
    )
    snapshot_response.raise_for_status()
    headers_seen.update(dict(snapshot_response.headers))
    rows, parse_status = parse_records(snapshot_response.text)
    return rows, f"{last_status}:{parse_status}", headers_seen


def parse_records(text: str) -> tuple[list[dict[str, Any]], str]:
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
            if isinstance(item, dict):
                records.extend(_rows_from_dict(item))
            elif isinstance(item, list):
                records.extend(row for row in item if isinstance(row, dict))
        return records, "ndjson_rows" if records else "unparseable_response"

    if isinstance(data, list):
        return [row for row in data if isinstance(row, dict)], "immediate_rows"
    if isinstance(data, dict):
        rows = _rows_from_dict(data)
        return rows if rows else [data], "immediate_data_rows" if rows else "immediate_object"
    return [], f"unexpected_response:{type(data).__name__}"


def _rows_from_dict(data: dict[str, Any]) -> list[dict[str, Any]]:
    rows = data.get("data") or data.get("results") or data.get("items")
    if isinstance(rows, list):
        return [row for row in rows if isinstance(row, dict)]
    if data.get("job_title") or data.get("company_name") or data.get("url"):
        return [data]
    return []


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
