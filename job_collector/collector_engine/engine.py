from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import timedelta
from typing import Iterable

from ..buckets import BUCKET_ORDER, UNCLASSIFIED, classify_job_bucket
from ..cache import SQLiteCache
from ..career_index import refresh_career_index
from ..config import DEFAULT_USER_AGENT, CollectorSettings, env_int
from ..discovery import DiscoveryEngine, DiscoveryReport
from ..filters import dedupe_key, evaluate_job
from ..fuzzy_dedupe import is_fuzzy_duplicate
from ..http import HttpClient
from ..models import JobPosting
from ..pipeline_models import (
    CollectorSnapshot,
    FilterStats,
    discovery_report_as_dict,
)
from ..sources import SourceAdapter, SourceContext, discover_source_adapters
from ..utils import now_utc


def build_adapters(
    context: SourceContext,
    names: Iterable[str] | None = None,
    source_toggles: dict[str, bool] | None = None,
) -> list[SourceAdapter]:
    adapters = discover_source_adapters()
    source_toggles = source_toggles or {}
    selected_names = []
    if names:
        for raw_name in names:
            selected_names.append(raw_name.strip().lower())
    else:
        selected_names = list(adapters)

    selected = []
    for name in selected_names:
        if not name:
            continue
        if name not in adapters:
            context.logger.warning("Unknown source '%s'; available sources: %s", name, ", ".join(adapters))
            continue
        if not _source_enabled(name, source_toggles):
            context.logger.info("Skipping disabled source: %s", name)
            continue
        selected.append(adapters[name](context))
    return selected


FREE_ATS_SOURCES = {
    "greenhouse",
    "lever",
    "ashby",
    "workday",
    "smartrecruiters",
    "bamboohr",
    "breezyhr",
    "workable",
    "recruitee",
    "jazzhr",
    "jobvite",
    "icims",
    "company_pages",
    "staffing_pages",
}

PAID_OR_OPTIONAL_SOURCES = {
    "adzuna",
    "apify",
    "brightdata_linkedin_jobs",
    "serpapi",
    "job_posting_feed",
    "rapidapi",
}


def _source_enabled(name: str, toggles: dict[str, bool]) -> bool:
    if name in FREE_ATS_SOURCES and toggles.get("free_ats", True) is False:
        return False
    if name in PAID_OR_OPTIONAL_SOURCES and name not in toggles:
        return False
    if toggles and name not in toggles and name not in FREE_ATS_SOURCES:
        return False
    return toggles.get(name, True)


class JobCollectorEngine:
    def __init__(
        self,
        env: dict[str, str],
        cache: SQLiteCache,
        logger: logging.Logger,
        settings: CollectorSettings | None = None,
    ):
        self.env = env
        self.settings = settings or CollectorSettings()
        self.cache = cache
        self.logger = logger
        self.http = HttpClient(
            cache=self.cache,
            logger=logger,
            user_agent=env.get("JOB_COLLECTOR_USER_AGENT", DEFAULT_USER_AGENT),
            cache_ttl_seconds=env_int(env, "CACHE_TTL_SECONDS", 900),
        )
        self.context = SourceContext(
            http=self.http,
            cache=self.cache,
            logger=logger,
            env=env,
            max_workers=env_int(env, "MAX_WORKERS", 8),
            target_keywords=self.settings.target_keywords,
            excluded_keywords=self.settings.excluded_keywords,
        )
        self.verify_links = env_int(env, "VERIFY_LINKS", 1) == 1
        self.discovery_engine = DiscoveryEngine(
            http=self.http,
            logger=logger,
            env=env,
            settings=self.settings.discovery,
            target_keywords=self.settings.target_keywords,
            max_workers=env_int(env, "MAX_WORKERS", 8),
        )

    def run(
        self,
        *,
        windows: list[tuple[str, timedelta]],
        limit: int,
        sources: Iterable[str] | None = None,
        refresh_index: bool = False,
        max_career_pages: int | None = None,
    ) -> CollectorSnapshot:
        if refresh_index or self.cache.career_page_count() == 0:
            refresh_career_index(self.cache, max_pages=max_career_pages)

        selected_source_names = self._selected_source_names(sources)
        final_jobs: list[JobPosting] = []
        final_stats = FilterStats()
        final_discovery_report = DiscoveryReport()
        final_raw_jobs: list[JobPosting] = []
        final_rejected_rows: list[dict[str, str]] = []
        final_label = windows[-1][0] if windows else "unknown"
        history_keys: set[str] = set()

        for index, (label, window) in enumerate(windows):
            since = now_utc() - window
            raw_jobs, discovery_report, source_metadata = self._collect_raw(since=since, limit=limit, sources=sources)
            filtered_jobs, stats, rejected_rows = self._normalize_dedupe(raw_jobs, since, history_keys, source_metadata)
            if self.verify_links:
                filtered_jobs = self._select_reachable(filtered_jobs, stats, rejected_rows)
            final_jobs = filtered_jobs
            final_stats = stats
            final_discovery_report = discovery_report
            final_raw_jobs = raw_jobs
            final_rejected_rows = rejected_rows
            final_label = label
            if len(filtered_jobs) >= limit or index == len(windows) - 1:
                break
            self.logger.info("Only found %s/%s job(s); expanding search window", len(filtered_jobs), limit)

        run_id = self.cache.start_collector_run(source_names=selected_source_names, window_label=final_label)
        self.cache.upsert_collected_jobs(final_jobs, run_id=run_id, status="active")
        self.cache.finish_collector_run(
            run_id,
            status="completed",
            raw_count=len(final_raw_jobs),
            stored_count=len(final_jobs),
            rejected_count=len(final_rejected_rows),
            metadata={
                "stats": final_stats.as_dict(),
                "discovery_report": discovery_report_as_dict(final_discovery_report),
                "rejected_rows": final_rejected_rows,
                "career_pages_indexed": self.cache.career_page_count(),
                "career_pages_crawled": self._career_pages_crawled(final_raw_jobs),
            },
        )
        self.logger.info("Stored %s normalized job(s) in SQLite collector run %s", len(final_jobs), run_id)
        return CollectorSnapshot(
            run_id=run_id,
            window_label=final_label,
            jobs=final_jobs,
            stats=final_stats,
            discovery_report=final_discovery_report,
            raw_jobs=final_raw_jobs,
            rejected_rows=final_rejected_rows,
        )

    def _selected_source_names(self, sources: Iterable[str] | None) -> list[str]:
        adapters = discover_source_adapters()
        if sources:
            return [part.strip().lower() for part in sources if part.strip()]
        return [
            name
            for name in adapters
            if _source_enabled(name, self.settings.source_toggles)
        ]

    def _collect_raw(
        self,
        *,
        since,
        limit: int,
        sources: Iterable[str] | None = None,
    ) -> tuple[list[JobPosting], DiscoveryReport, dict[str, int | bool]]:
        adapters = build_adapters(self.context, sources, self.settings.source_toggles)
        all_jobs: list[JobPosting] = []
        discovery_report = DiscoveryReport()
        source_failures: dict[str, str] = {}
        source_metadata: dict[str, int | bool] = {}

        self.logger.info("Searching %s source(s) since %s", len(adapters), since.date().isoformat())
        with ThreadPoolExecutor(max_workers=min(len(adapters), 6) or 1) as executor:
            futures = {executor.submit(adapter.collect, since, limit): adapter for adapter in adapters}
            for future in as_completed(futures):
                adapter = futures[future]
                source_name = adapter.name
                try:
                    source_jobs = future.result()
                    self.logger.info("%s returned %s raw posting(s)", source_name, len(source_jobs))
                    all_jobs.extend(source_jobs)
                    metadata = getattr(adapter, "source_metadata", None)
                    if isinstance(metadata, dict):
                        for key, value in metadata.items():
                            if isinstance(value, bool):
                                source_metadata[key] = bool(source_metadata.get(key, False)) or value
                            elif isinstance(value, int):
                                source_metadata[key] = int(source_metadata.get(key, 0) or 0) + value
                except Exception as exc:
                    source_failures[source_name] = str(exc)
                    self.logger.warning("%s failed: %s", source_name, exc)

        try:
            discovered_jobs, discovery_report = self.discovery_engine.collect(since, limit)
            self.logger.info("discovery returned %s raw posting(s)", len(discovered_jobs))
            all_jobs.extend(discovered_jobs)
        except Exception as exc:
            discovery_report.provider_failures["discovery"] = str(exc)
            self.logger.warning("discovery failed: %s", exc)

        if source_failures:
            discovery_report.provider_failures.update(source_failures)

        return all_jobs, discovery_report, source_metadata

    def _normalize_dedupe(
        self,
        jobs: Iterable[JobPosting],
        since,
        history_keys: set[str],
        source_metadata: dict[str, int | bool] | None = None,
    ) -> tuple[list[JobPosting], FilterStats, list[dict[str, str]]]:
        raw_jobs = list(jobs)
        stats = FilterStats(total_found=len(raw_jobs))
        deduped: dict[str, JobPosting] = {}
        deduped_values: list[JobPosting] = []
        rejected_rows: list[dict[str, str]] = []

        for job in raw_jobs:
            eligible, reason = evaluate_job(
                job,
                since,
                self.settings.excluded_keywords,
                self.settings.target_keywords,
                include_contract=self.settings.include_contract,
                include_unknown_employment_type=self.settings.include_unknown_employment_type,
                include_unknown_posted_date=self.settings.include_unknown_posted_date,
                exclude_senior_roles=self.settings.exclude_senior_roles,
                exclude_c2c_only=self.settings.exclude_c2c_only,
            )
            if not eligible:
                stats.bucket_summary.rejected[self._bucket_for_debug(job)] += 1
                stats.record_rejection(reason)
                rejected_rows.append(self._rejected_row(job, reason))
                continue

            key = dedupe_key(job)
            if key in history_keys:
                stats.bucket_summary.rejected[self._bucket_for_debug(job)] += 1
                stats.duplicates_removed += 1
                stats.history_duplicates_removed += 1
                stats.removed_by_duplicate_history += 1
                stats.record_drop_reason("duplicate/history")
                rejected_rows.append(self._rejected_row(job, "duplicate/history"))
                continue
            if key in deduped:
                stats.bucket_summary.rejected[self._bucket_for_debug(job)] += 1
                stats.duplicates_removed += 1
                stats.removed_by_duplicate_history += 1
                stats.record_drop_reason("duplicate")
                rejected_rows.append(self._rejected_row(job, "duplicate"))
                continue
            if is_fuzzy_duplicate(job, deduped_values):
                stats.bucket_summary.rejected[self._bucket_for_debug(job)] += 1
                stats.duplicates_removed += 1
                stats.fuzzy_duplicates_removed += 1
                stats.record_drop_reason("fuzzy duplicate")
                rejected_rows.append(self._rejected_row(job, "fuzzy duplicate"))
                continue
            deduped[key] = job
            deduped_values.append(job)

        for candidate in deduped.values():
            bucket = classify_job_bucket(candidate)
            if bucket in BUCKET_ORDER:
                stats.bucket_summary.total_collected[bucket] += 1

        final_jobs = list(deduped.values())
        self._attach_adaptive_stats(stats, final_jobs, source_metadata or {})
        return final_jobs, stats, rejected_rows

    @staticmethod
    def _attach_adaptive_stats(
        stats: FilterStats,
        final_jobs: list[JobPosting],
        source_metadata: dict[str, int | bool],
    ) -> None:
        stats.adaptive_search_enabled = bool(source_metadata.get("adaptive_search_enabled"))
        stats.adaptive_search_queries_run = int(source_metadata.get("adaptive_search_queries_run") or 0)
        stats.adaptive_search_raw_jobs = int(source_metadata.get("adaptive_search_raw_jobs") or 0)
        stats.adaptive_search_unique_jobs = int(source_metadata.get("adaptive_search_unique_jobs") or 0)
        stats.adaptive_search_new_jobs = sum(
            1 for job in final_jobs if "brightdata:linkedinjobs:adaptive" in job.source.lower()
        )

    def _select_reachable(
        self,
        candidates: list[JobPosting],
        stats: FilterStats,
        rejected_rows: list[dict[str, str]],
    ) -> list[JobPosting]:
        selected: list[JobPosting] = []
        max_workers = max(4, min(self.context.max_workers * 2, 24))
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            future_to_job = {}
            for job in candidates:
                if self._trusted_linkedin_dataset_link(job):
                    selected.append(job)
                    continue
                future_to_job[executor.submit(self.http.inspect_link, job.apply_link)] = job

            for future in as_completed(future_to_job):
                job = future_to_job[future]
                try:
                    inspection = future.result()
                except Exception:
                    inspection = None

                if inspection and inspection.reachable:
                    selected.append(job)
                else:
                    reason = inspection.rejection_reason if inspection else "link verification"
                    if reason == "link verification":
                        stats.link_failures_removed += 1
                        stats.record_drop_reason("link verification")
                    else:
                        stats.record_rejection(reason)
                    rejected_rows.append(self._rejected_row(job, reason))
                    self.logger.debug("Dropping apply link after verification (%s): %s", reason, job.apply_link)
        return selected

    @staticmethod
    def _trusted_linkedin_dataset_link(job: JobPosting) -> bool:
        return (
            "brightdata:linkedinjobs" in job.source.lower()
            and "linkedin.com/jobs/view" in job.apply_link.lower()
            and job.posted_at is not None
        )

    @staticmethod
    def _bucket_for_debug(job: JobPosting) -> str:
        bucket = classify_job_bucket(job)
        return bucket if bucket in BUCKET_ORDER else UNCLASSIFIED

    @staticmethod
    def _rejected_row(job: JobPosting, reason: str) -> dict[str, str]:
        return {
            "Company": job.company,
            "Job Title": job.title,
            "Location": job.location,
            "Source": job.source,
            "ATS Provider": job.ats_provider,
            "Apply Link": job.apply_link,
            "Rejection Reason": reason,
            "Description Snippet": job.description_snippet or job.description[:240],
        }

    @staticmethod
    def _career_pages_crawled(jobs: Iterable[JobPosting]) -> int:
        return len({job.source for job in jobs if job.source})
