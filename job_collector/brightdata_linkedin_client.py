from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any

import requests

from .adaptive_search import LinkedInSearchInput
from .utils import first_nonempty, normalize_space


DATASET_ID = "gd_lpfll7v5hcqtkxl6l"
SCRAPE_ENDPOINT = "https://api.brightdata.com/datasets/v3/scrape"
PROGRESS_ENDPOINT = "https://api.brightdata.com/datasets/v3/progress/{snapshot_id}"
SNAPSHOT_ENDPOINT = "https://api.brightdata.com/datasets/v3/snapshot/{snapshot_id}"
READY_STATUSES = {"ready", "done", "completed", "success"}
FAILED_STATUSES = {"failed", "error", "canceled", "cancelled"}


@dataclass
class BrightDataLinkedInResult:
    rows: list[dict[str, Any]]
    raw_status: str
    headers: dict[str, str]
    snapshot_id: str = ""
    poll_duration_seconds: float = 0.0
    parse_mode: str = "json"


class BrightDataLinkedInError(RuntimeError):
    pass


class BrightDataSnapshotTimeout(BrightDataLinkedInError):
    pass


def submit_linkedin_jobs_snapshot(
    *,
    api_key: str,
    dataset_id: str,
    queries: list[str] | None = None,
    search_inputs: list[LinkedInSearchInput] | None = None,
    time_range: str,
    request_timeout_seconds: int,
    snapshot_timeout_seconds: int,
    poll_interval_seconds: int,
) -> BrightDataLinkedInResult:
    inputs = search_inputs or [
        LinkedInSearchInput(keyword=query, location="United States", time_range=time_range)
        for query in (queries or [])
    ]
    payload = {
        "input": [
            {
                "keyword": item.keyword,
                "location": item.location,
                "country": "US",
                "time_range": item.time_range or time_range,
                "selective_search": True,
            }
            for item in inputs
        ]
    }
    response = requests.post(
        SCRAPE_ENDPOINT,
        params={
            "dataset_id": dataset_id,
            "type": "discover_new",
            "discover_by": "keyword",
            "include_errors": "true",
        },
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json=payload,
        timeout=request_timeout_seconds,
    )
    response.raise_for_status()
    headers = dict(response.headers)
    rows, parse_mode, status = parse_records(response.text)
    snapshot_id = snapshot_id_from_rows(rows)
    if snapshot_id:
        snapshot = fetch_linkedin_jobs_snapshot(
            api_key=api_key,
            snapshot_id=snapshot_id,
            request_timeout_seconds=request_timeout_seconds,
            snapshot_timeout_seconds=snapshot_timeout_seconds,
            poll_interval_seconds=poll_interval_seconds,
        )
        headers.update(snapshot.headers)
        return snapshot
    return BrightDataLinkedInResult(
        rows=rows,
        raw_status=status,
        headers=headers,
        parse_mode=parse_mode,
    )


def fetch_linkedin_jobs_snapshot(
    *,
    api_key: str,
    snapshot_id: str,
    request_timeout_seconds: int,
    snapshot_timeout_seconds: int,
    poll_interval_seconds: int,
) -> BrightDataLinkedInResult:
    headers = {"Authorization": f"Bearer {api_key}"}
    headers_seen: dict[str, str] = {}
    deadline = time.monotonic() + snapshot_timeout_seconds
    started = time.monotonic()
    last_status = "unknown"

    while time.monotonic() < deadline:
        progress_response = requests.get(
            PROGRESS_ENDPOINT.format(snapshot_id=snapshot_id),
            headers=headers,
            timeout=request_timeout_seconds,
        )
        progress_response.raise_for_status()
        headers_seen.update(dict(progress_response.headers))
        progress = progress_response.json()
        last_status = normalize_space(
            first_nonempty(
                progress.get("status") if isinstance(progress, dict) else "",
                progress.get("state") if isinstance(progress, dict) else "",
            )
        ).lower()
        if last_status in READY_STATUSES:
            poll_duration = time.monotonic() - started
            snapshot_response = requests.get(
                SNAPSHOT_ENDPOINT.format(snapshot_id=snapshot_id),
                params={"format": "json"},
                headers=headers,
                timeout=request_timeout_seconds,
            )
            snapshot_response.raise_for_status()
            headers_seen.update(dict(snapshot_response.headers))
            rows, parse_mode, parse_status = parse_records(snapshot_response.text)
            return BrightDataLinkedInResult(
                rows=rows,
                raw_status=f"snapshot:{last_status}:{parse_status}:{snapshot_id}",
                headers=headers_seen,
                snapshot_id=snapshot_id,
                poll_duration_seconds=round(poll_duration, 1),
                parse_mode=parse_mode,
            )
        if last_status in FAILED_STATUSES:
            poll_duration = time.monotonic() - started
            raise BrightDataLinkedInError(
                f"Bright Data LinkedIn snapshot {snapshot_id} failed with status {last_status} "
                f"after {poll_duration:.1f}s"
            )
        time.sleep(max(1, poll_interval_seconds))

    poll_duration = time.monotonic() - started
    raise BrightDataSnapshotTimeout(
        f"Bright Data LinkedIn snapshot {snapshot_id} not ready after {poll_duration:.1f}s "
        f"(last_status={last_status})"
    )


def parse_records(text: str) -> tuple[list[dict[str, Any]], str, str]:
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
            records.extend(rows_from_any(item))
        return records, "ndjson", "ndjson_rows" if records else "unparseable_response"

    records = rows_from_any(data)
    if isinstance(data, list):
        return records, "json", "immediate_rows"
    if isinstance(data, dict):
        return records if records else [data], "json", "immediate_data_rows" if records else "immediate_object"
    return [], "json", f"unexpected_response:{type(data).__name__}"


def rows_from_any(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, list):
        return [row for row in data if isinstance(row, dict)]
    if not isinstance(data, dict):
        return []
    rows = data.get("data") or data.get("results") or data.get("items")
    if isinstance(rows, list):
        return [row for row in rows if isinstance(row, dict)]
    if data.get("job_title") or data.get("company_name") or data.get("url"):
        return [data]
    return []


def snapshot_id_from_rows(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return ""
    row = rows[0]
    explicit_snapshot = first_nonempty(row.get("snapshot_id"), row.get("snapshot"))
    if explicit_snapshot:
        return explicit_snapshot
    if row.get("job_title") or row.get("company_name") or row.get("url"):
        return ""
    return first_nonempty(row.get("id"))
