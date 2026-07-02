from __future__ import annotations

import csv
import json
import logging
import re
import time
from dataclasses import asdict, dataclass
from datetime import timedelta
from pathlib import Path

from .cache import SQLiteCache
from .config import DEFAULT_USER_AGENT, CollectorSettings, env_int, load_env, load_settings
from .filters import dedupe_key, evaluate_job
from .http import HttpClient
from .models import JobPosting
from .sources.adzuna import AdzunaAdapter
from .sources.base import SourceContext
from .sources.job_posting_feed import JobPostingFeedAdapter
from .sources.rapidapi import RapidAPIAdapter
from .sources.serpapi import SerpAPIAdapter
from .utils import now_utc


FRONTEND_RE = re.compile(r"\b(front[\s-]?end|frontend|ui|web|javascript|typescript)\b", re.I)
REACT_RE = re.compile(r"\breact\b", re.I)


@dataclass
class BoosterComparisonRow:
    provider: str
    raw_jobs: int
    frontend_jobs: int
    react_jobs: int
    duplicates: int
    dead_links: int
    average_freshness_hours: str
    direct_apply_links: int
    final_exported_jobs: int
    execution_time_seconds: float
    api_calls_consumed: int
    usable_jobs_per_call: str
    cost_per_exported_job: str
    status: str


def compare_boosters(
    *,
    hours: int = 24,
    limit: int = 150,
    max_calls: int | None = None,
    output_csv: str | Path = "booster_comparison.csv",
    output_json: str | Path = "booster_comparison.json",
    verify_links: bool = True,
) -> list[BoosterComparisonRow]:
    logger = logging.getLogger("job_collector.compare_boosters")
    env = load_env()
    if max_calls is not None:
        safe_max_calls = str(max(0, max_calls))
        env["RAPIDAPI_MAX_QUERIES"] = safe_max_calls
        env["JOB_POSTING_FEED_MAX_QUERIES"] = safe_max_calls
        env["SERPAPI_MAX_CALLS"] = safe_max_calls
        env["ADZUNA_MAX_CALLS"] = safe_max_calls
    settings = load_settings()
    cache = SQLiteCache(env.get("COMPARE_CACHE", ".cache/booster_compare.sqlite3"))
    http = HttpClient(
        cache=cache,
        logger=logger,
        user_agent=env.get("JOB_COLLECTOR_USER_AGENT", DEFAULT_USER_AGENT),
        cache_ttl_seconds=env_int(env, "CACHE_TTL_SECONDS", 900),
    )
    context = SourceContext(
        http=http,
        cache=cache,
        logger=logger,
        env=env,
        max_workers=env_int(env, "MAX_WORKERS", 8),
        target_keywords=settings.target_keywords,
        excluded_keywords=settings.excluded_keywords,
    )
    since = now_utc() - timedelta(hours=hours)
    adapters = [
        ("JSearch", RapidAPIAdapter(context), env.get("JSEARCH_COST_PER_CALL", "")),
        ("SerpAPI Google Jobs", SerpAPIAdapter(context), env.get("SERPAPI_COST_PER_CALL", "")),
        ("Job Posting Feed API", JobPostingFeedAdapter(context), env.get("JOB_POSTING_FEED_COST_PER_CALL", "")),
        ("Adzuna", AdzunaAdapter(context), env.get("ADZUNA_COST_PER_CALL", "")),
    ]
    rows: list[BoosterComparisonRow] = []
    try:
        for provider, adapter, cost_per_call in adapters:
            rows.append(_compare_one(provider, adapter, since, limit, settings, http, verify_links, cost_per_call))
    finally:
        cache.close()

    _write_csv(rows, output_csv)
    Path(output_json).write_text(json.dumps([asdict(row) for row in rows], indent=2), encoding="utf-8")
    return rows


def _compare_one(
    provider: str,
    adapter,
    since,
    limit: int,
    settings: CollectorSettings,
    http: HttpClient,
    verify_links: bool,
    cost_per_call: str,
) -> BoosterComparisonRow:
    started = time.perf_counter()
    raw_jobs = adapter.collect(since, limit)
    adapter_metrics = getattr(adapter, "last_metrics", {})
    if not raw_jobs and adapter_metrics.get("api_calls_consumed", 0) == 0:
        status = "skipped: missing or unconfigured API key"
    elif not raw_jobs and adapter_metrics.get("failed_calls", 0):
        status = f"failed: {adapter_metrics.get('last_error', 'API calls failed')}"
    else:
        status = "ok"

    frontend_jobs = sum(1 for job in raw_jobs if _matches(FRONTEND_RE, job))
    react_jobs = sum(1 for job in raw_jobs if _matches(REACT_RE, job))
    deduped: dict[str, JobPosting] = {}
    duplicates = int(adapter_metrics.get("duplicates_removed", 0) or 0)
    dead_links = 0
    for job in raw_jobs:
        eligible, _ = evaluate_job(
            job,
            since,
            settings.excluded_keywords,
            settings.target_keywords,
            include_contract=settings.include_contract,
            include_unknown_employment_type=settings.include_unknown_employment_type,
            include_unknown_posted_date=settings.include_unknown_posted_date,
            exclude_senior_roles=settings.exclude_senior_roles,
            exclude_c2c_only=settings.exclude_c2c_only,
        )
        if not eligible:
            continue
        key = dedupe_key(job)
        if key in deduped:
            duplicates += 1
            continue
        deduped[key] = job

    final_jobs: list[JobPosting] = []
    for job in deduped.values():
        if len(final_jobs) >= limit:
            break
        if verify_links and not http.is_reachable(job.apply_link):
            dead_links += 1
            continue
        final_jobs.append(job)

    api_calls = int(adapter_metrics.get("api_calls_consumed", 0) or 0)
    direct_links = int(adapter_metrics.get("direct_apply_links", 0) or 0)
    execution_time = round(time.perf_counter() - started, 3)
    average_freshness = _average_freshness_hours(final_jobs)
    return BoosterComparisonRow(
        provider=provider,
        raw_jobs=len(raw_jobs),
        frontend_jobs=frontend_jobs,
        react_jobs=react_jobs,
        duplicates=duplicates,
        dead_links=dead_links,
        average_freshness_hours=average_freshness,
        direct_apply_links=direct_links,
        final_exported_jobs=len(final_jobs),
        execution_time_seconds=execution_time,
        api_calls_consumed=api_calls,
        usable_jobs_per_call=_usable_per_call(len(final_jobs), api_calls),
        cost_per_exported_job=_cost_per_export(api_calls, len(final_jobs), cost_per_call),
        status=status,
    )


def _matches(pattern: re.Pattern, job: JobPosting) -> bool:
    return bool(pattern.search(f"{job.title} {job.description}"))


def _average_freshness_hours(jobs: list[JobPosting]) -> str:
    ages = [
        max((now_utc() - job.posted_at).total_seconds() / 3600, 0)
        for job in jobs
        if job.posted_at is not None
    ]
    if not ages:
        return "Unknown"
    return f"{sum(ages) / len(ages):.1f}"


def _cost_per_export(api_calls: int, exported: int, cost_per_call: str) -> str:
    if exported <= 0:
        return "Unknown"
    try:
        cost = float(cost_per_call)
    except (TypeError, ValueError):
        return "Unknown"
    return f"{(api_calls * cost) / exported:.6f}"


def _usable_per_call(exported: int, api_calls: int) -> str:
    if api_calls <= 0:
        return "0.00"
    return f"{exported / api_calls:.2f}"


def _write_csv(rows: list[BoosterComparisonRow], output_path: str | Path) -> None:
    path = Path(output_path)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(BoosterComparisonRow.__dataclass_fields__))
        writer.writeheader()
        writer.writerows(asdict(row) for row in rows)
