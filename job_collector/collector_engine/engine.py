from __future__ import annotations

import logging
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import timedelta
from time import perf_counter
from typing import Iterable

from ..buckets import BUCKET_ORDER, UNCLASSIFIED, classify_job_bucket
from ..cache import SQLiteCache
from ..career_index import refresh_career_index
from ..config import DEFAULT_USER_AGENT, CollectorSettings, env_int
from ..discovery import DiscoveryEngine, DiscoveryReport
from ..filters import (
    contains_seniority_title,
    dedupe_key,
    evaluate_job,
    has_hard_title_exclusion,
    is_malformed_title,
    location_looks_us,
    role_matches,
)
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
    ) -> tuple[list[JobPosting], DiscoveryReport, dict[str, object]]:
        adapters = build_adapters(self.context, sources, self.settings.source_toggles)
        all_jobs: list[JobPosting] = []
        discovery_report = DiscoveryReport()
        source_failures: dict[str, str] = {}
        source_metadata: dict[str, object] = {}

        self.logger.info("Searching %s source(s) since %s", len(adapters), since.date().isoformat())
        with ThreadPoolExecutor(max_workers=min(len(adapters), 6) or 1) as executor:
            futures = {executor.submit(self._collect_adapter, adapter, since, limit): adapter for adapter in adapters}
            for future in as_completed(futures):
                adapter = futures[future]
                source_name = adapter.name
                try:
                    source_jobs, runtime_seconds = future.result()
                    self.logger.info("%s returned %s raw posting(s)", source_name, len(source_jobs))
                    all_jobs.extend(source_jobs)
                    self._merge_source_runtime_metadata(source_metadata, source_name, source_jobs, runtime_seconds)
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

    @staticmethod
    def _collect_adapter(adapter: SourceAdapter, since, limit: int) -> tuple[list[JobPosting], float]:
        started = perf_counter()
        jobs = adapter.collect(since, limit)
        return jobs, round(perf_counter() - started, 3)

    @staticmethod
    def _merge_source_runtime_metadata(
        source_metadata: dict[str, object],
        source_name: str,
        source_jobs: list[JobPosting],
        runtime_seconds: float,
    ) -> None:
        by_source = source_metadata.setdefault("source_runtime_by_source", {})
        if not isinstance(by_source, dict):
            return
        grouped = Counter(source_group(job) for job in source_jobs)
        if not grouped:
            grouped[source_name] = 0
        for src, raw_count in grouped.items():
            current = by_source.setdefault(
                src,
                {
                    "adapter": source_name,
                    "raw_rows": 0,
                    "runtime_seconds": 0.0,
                },
            )
            if not isinstance(current, dict):
                continue
            current["adapter"] = source_name
            current["raw_rows"] = int(current.get("raw_rows") or 0) + int(raw_count)
            current["runtime_seconds"] = round(float(current.get("runtime_seconds") or 0.0) + runtime_seconds, 3)

    def _normalize_dedupe(
        self,
        jobs: Iterable[JobPosting],
        since,
        history_keys: set[str],
        source_metadata: dict[str, object] | None = None,
    ) -> tuple[list[JobPosting], FilterStats, list[dict[str, str]]]:
        raw_jobs = list(jobs)
        stats = FilterStats(total_found=len(raw_jobs))
        raw_jobs, early_rejected_rows = self._apply_ats_quality_gates(raw_jobs, since, stats, source_metadata or {})
        deduped: dict[str, JobPosting] = {}
        deduped_values: list[JobPosting] = []
        rejected_rows: list[dict[str, str]] = list(early_rejected_rows)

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
        self._attach_ats_quality_gate_visible_counts(stats, final_jobs)
        return final_jobs, stats, rejected_rows

    def _apply_ats_quality_gates(
        self,
        jobs: list[JobPosting],
        since,
        stats: FilterStats,
        source_metadata: dict[str, object],
    ) -> tuple[list[JobPosting], list[dict[str, str]]]:
        retained: list[JobPosting] = []
        rejected_rows: list[dict[str, str]] = []
        source_stats: dict[str, dict[str, object]] = {}
        removed_by_reason: Counter[str] = Counter()

        for job in jobs:
            if not is_ats_source(job):
                retained.append(job)
                continue

            src = source_group(job)
            entry = source_stats.setdefault(
                src,
                {
                    "raw_rows": 0,
                    "rows_removed_by_early_gate": 0,
                    "rows_retained": 0,
                    "visible_jobs_retained": 0,
                    "runtime_seconds": 0.0,
                    "removed_by_reason": {},
                },
            )
            entry["raw_rows"] = int(entry["raw_rows"]) + 1
            reason = self._ats_quality_gate_reason(job, since)
            if reason:
                entry["rows_removed_by_early_gate"] = int(entry["rows_removed_by_early_gate"]) + 1
                reason_counts = dict(entry.get("removed_by_reason") or {})
                reason_counts[reason] = int(reason_counts.get(reason, 0)) + 1
                entry["removed_by_reason"] = reason_counts
                removed_by_reason[reason] += 1
                stats.bucket_summary.rejected[self._bucket_for_debug(job)] += 1
                stats.record_rejection(reason)
                rejected_rows.append(self._rejected_row(job, reason))
                continue
            entry["rows_retained"] = int(entry["rows_retained"]) + 1
            retained.append(job)

        runtime_by_source = source_metadata.get("source_runtime_by_source")
        if isinstance(runtime_by_source, dict):
            for src, entry in source_stats.items():
                runtime_entry = runtime_by_source.get(src)
                if isinstance(runtime_entry, dict):
                    entry["runtime_seconds"] = float(runtime_entry.get("runtime_seconds") or 0.0)

        stats.ats_quality_gate_raw_rows = sum(int(row["raw_rows"]) for row in source_stats.values())
        stats.ats_quality_gate_removed_rows = sum(int(row["rows_removed_by_early_gate"]) for row in source_stats.values())
        stats.ats_quality_gate_retained_rows = sum(int(row["rows_retained"]) for row in source_stats.values())
        stats.ats_quality_gate_removed_by_reason = dict(removed_by_reason.most_common())
        stats.ats_quality_gate_by_source = source_stats
        return retained, rejected_rows

    def _ats_quality_gate_reason(self, job: JobPosting, since) -> str:
        if job.posted_at and job.posted_at < since:
            return "early_ats_freshness"
        if confidently_non_us_location(job.location):
            return "early_ats_us_location"
        title = job.title.strip()
        if is_malformed_title(title):
            return "early_ats_title_calibration"
        lower_title = title.lower()
        if is_generic_software_or_product_title(lower_title):
            return ""
        if has_hard_title_exclusion(title) or contains_seniority_title(title):
            return "early_ats_title_calibration"
        if title and job.description and not role_matches(title, job.description, (), self.settings.target_keywords):
            return "early_ats_title_calibration"
        return ""

    @staticmethod
    def _attach_ats_quality_gate_visible_counts(stats: FilterStats, final_jobs: list[JobPosting]) -> None:
        if not stats.ats_quality_gate_by_source:
            return
        visible_counts = Counter(source_group(job) for job in final_jobs if is_ats_source(job))
        for src, count in visible_counts.items():
            entry = stats.ats_quality_gate_by_source.setdefault(
                src,
                {
                    "raw_rows": 0,
                    "rows_removed_by_early_gate": 0,
                    "rows_retained": 0,
                    "visible_jobs_retained": 0,
                    "runtime_seconds": 0.0,
                    "removed_by_reason": {},
                },
            )
            entry["visible_jobs_retained"] = int(count)

    @staticmethod
    def _attach_adaptive_stats(
        stats: FilterStats,
        final_jobs: list[JobPosting],
        source_metadata: dict[str, object],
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


def source_group(job: JobPosting) -> str:
    src = job.source or ""
    if src.startswith("BrightData:"):
        return "BrightData"
    return src.split(":", 1)[0] if ":" in src else (src or "Unknown")


def is_ats_source(job: JobPosting) -> bool:
    src = (job.source or "").lower()
    link = (job.apply_link or "").lower()
    return bool(src) and "brightdata:linkedinjobs" not in src and "linkedin.com/jobs" not in link


def confidently_non_us_location(location: str) -> bool:
    value = (location or "").strip()
    if not value:
        return False
    lower = value.lower()
    if lower in {"remote", "multiple locations", "various locations", "hybrid", "onsite"}:
        return False
    if location_looks_us(value):
        return False
    non_us_markers = [
        "canada",
        "europe",
        "emea",
        "apac",
        "australia",
        "india",
        "united kingdom",
        "uk",
        "germany",
        "france",
        "netherlands",
        "ireland",
        "singapore",
        "japan",
        "brazil",
        "mexico",
        "spain",
        "poland",
    ]
    if any(marker in lower for marker in non_us_markers):
        return True
    if "," in value and not any(token in lower for token in ("united states", "usa", "u.s.", " us")):
        return True
    return False


def is_generic_software_or_product_title(title: str) -> bool:
    value = title.lower()
    generic = (
        "software engineer" in value
        or "software developer" in value
        or "product engineer" in value
    )
    if not generic:
        return False
    strong_signals = ("frontend", "front-end", "react", "ui", "web", "javascript", "typescript", "full stack", "full-stack")
    return not any(signal in value for signal in strong_signals)
