from __future__ import annotations

import logging
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from collections import Counter
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Iterable

from .audit import export_rejected_title_audit, title_pattern
from .buckets import BUCKET_ORDER, BUCKET_TARGET, UNCLASSIFIED, BucketSummary, classify_job_bucket
from .cache import SQLiteCache
from .career_index import refresh_career_index
from .classification import enrich_job
from .config import DEFAULT_USER_AGENT, CollectorSettings, env_int
from .discovery import DiscoveryEngine, DiscoveryReport
from .export import (
    debug_paths,
    default_html_path,
    export_csv,
    export_html,
    export_raw_debug,
    export_rejected_debug,
)
from .filters import dedupe_key, evaluate_job, matches_recoverable_title
from .fuzzy_dedupe import is_fuzzy_duplicate
from .http import HttpClient
from .models import JobPosting
from .sources import SourceAdapter, SourceContext, discover_source_adapters
from .utils import now_utc


@dataclass
class FilterStats:
    total_found: int = 0
    invalid_removed: int = 0
    duplicates_removed: int = 0
    history_duplicates_removed: int = 0
    link_failures_removed: int = 0
    removed_by_freshness: int = 0
    removed_by_location: int = 0
    removed_by_title_role: int = 0
    removed_by_seniority: int = 0
    removed_by_excluded_keywords: int = 0
    removed_by_c2c: int = 0
    removed_by_missing_apply_link: int = 0
    removed_by_duplicate_history: int = 0
    fuzzy_duplicates_removed: int = 0
    recovered_jobs_count: int = 0
    recovered_title_patterns: dict[str, int] = field(default_factory=dict)
    career_pages_indexed: int = 0
    career_pages_crawled: int = 0
    provider_counts: dict[str, int] | None = None
    category_counts: dict[str, int] | None = None
    opt_counts: dict[str, int] | None = None
    match_counts: dict[str, int] | None = None
    rejection_reason_counts: dict[str, int] = field(default_factory=dict)
    bucket_summary: BucketSummary = field(default_factory=BucketSummary)

    def record_rejection(self, reason: str) -> None:
        self.invalid_removed += 1
        self.record_drop_reason(reason)
        if reason == "freshness":
            self.removed_by_freshness += 1
        elif reason == "US/location":
            self.removed_by_location += 1
        elif reason == "title/role mismatch":
            self.removed_by_title_role += 1
        elif reason == "seniority":
            self.removed_by_seniority += 1
        elif reason == "excluded keywords":
            self.removed_by_excluded_keywords += 1
        elif reason == "C2C-only":
            self.removed_by_c2c += 1
        elif reason in {"missing apply link", "missing company/title"}:
            self.removed_by_missing_apply_link += 1

    def record_drop_reason(self, reason: str) -> None:
        self.rejection_reason_counts[reason] = self.rejection_reason_counts.get(reason, 0) + 1


@dataclass
class RunSummary:
    total_found: int
    duplicates_removed: int
    final_jobs_exported: int
    remote_count: int
    hybrid_count: int
    onsite_count: int
    full_time_count: int
    contract_count: int
    window_label: str
    removed_by_freshness: int = 0
    removed_by_location: int = 0
    removed_by_title_role: int = 0
    removed_by_seniority: int = 0
    removed_by_excluded_keywords: int = 0
    removed_by_c2c: int = 0
    removed_by_missing_apply_link: int = 0
    link_failures_removed: int = 0
    removed_by_duplicate_history: int = 0
    fuzzy_duplicates_removed: int = 0
    recovered_jobs_count: int = 0
    recovered_title_patterns: dict[str, int] = field(default_factory=dict)
    career_pages_indexed: int = 0
    career_pages_crawled: int = 0
    provider_counts: dict[str, int] = field(default_factory=dict)
    category_counts: dict[str, int] = field(default_factory=dict)
    opt_counts: dict[str, int] = field(default_factory=dict)
    match_counts: dict[str, int] = field(default_factory=dict)
    top_rejection_reasons: dict[str, int] = field(default_factory=dict)
    booster_message: str = ""
    discovery_report: DiscoveryReport | None = None

    def lines(self) -> list[str]:
        lines = [
            "Final run summary:",
            f"  Search window used: {self.window_label}",
            f"  Final jobs exported: {self.final_jobs_exported}",
            f"  Remote count: {self.remote_count}",
            f"  Hybrid count: {self.hybrid_count}",
            f"  Onsite count: {self.onsite_count}",
            f"  Full-time count: {self.full_time_count}",
            f"  Contract count: {self.contract_count}",
        ]
        if self.booster_message:
            lines.append(f"  Note: {self.booster_message}")
        return lines


@dataclass
class RunResult:
    jobs: list[JobPosting]
    csv_path: Path
    html_path: Path
    summary: RunSummary
    stats: FilterStats
    discovery_report: DiscoveryReport
    raw_debug_path: Path
    rejected_debug_path: Path
    run_summary_path: Path
    bucket_summary_path: Path
    rejected_title_audit_path: Path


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


class JobCollector:
    def __init__(
        self,
        env: dict[str, str],
        cache_path: str,
        logger: logging.Logger,
        settings: CollectorSettings | None = None,
    ):
        self.env = env
        self.settings = settings or CollectorSettings()
        self.cache = SQLiteCache(cache_path)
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
        output: str,
        html_output: str | None = None,
        sources: Iterable[str] | None = None,
        include_seen: bool = False,
        refresh_index: bool = False,
        max_career_pages: int | None = None,
    ) -> RunResult:
        if refresh_index or self.cache.career_page_count() == 0:
            refresh_career_index(self.cache, max_pages=max_career_pages)
        history_keys: set[str] = set()
        final_jobs: list[JobPosting] = []
        final_stats = FilterStats()
        final_discovery_report = DiscoveryReport()
        final_raw_jobs: list[JobPosting] = []
        final_rejected_rows: list[dict[str, str]] = []
        final_label = windows[-1][0] if windows else "unknown"

        for index, (label, window) in enumerate(windows):
            since = now_utc() - window
            raw_jobs, discovery_report = self._collect_raw(since=since, limit=limit, sources=sources)
            filtered_jobs, stats, rejected_rows = self._filter_dedupe_sort(raw_jobs, since, limit, history_keys)
            final_jobs = filtered_jobs
            final_stats = stats
            final_discovery_report = discovery_report
            final_raw_jobs = raw_jobs
            final_rejected_rows = rejected_rows
            final_label = label
            if len(filtered_jobs) >= limit or index == len(windows) - 1:
                break
            self.logger.info("Only found %s/%s job(s); expanding search window", len(filtered_jobs), limit)

        csv_path = export_csv(final_jobs, output)
        html_path = export_html(final_jobs, html_output or default_html_path(output))
        raw_debug_path, rejected_debug_path = debug_paths(output)
        export_raw_debug([enrich_job(job) for job in final_raw_jobs], raw_debug_path)
        export_rejected_debug(final_rejected_rows, rejected_debug_path)
        rejected_title_audit_path = Path(output).with_name("rejected_title_audit.csv")
        export_rejected_title_audit(final_rejected_rows, rejected_title_audit_path)
        self.cache.record_jobs([(dedupe_key(job), job.source) for job in final_jobs])
        summary = self._summary(final_jobs, final_stats, final_label, final_discovery_report)
        summary.career_pages_indexed = self.cache.career_page_count()
        summary.career_pages_crawled = self._career_pages_crawled(final_raw_jobs)
        summary.booster_message = self._booster_message(len(final_jobs), limit)
        run_summary_path = Path(output).with_name("run_summary.json")
        bucket_summary_path = Path(output).with_name("bucket_summary.json")
        self._export_run_summary(summary, run_summary_path)
        self._export_bucket_summary(final_stats.bucket_summary, bucket_summary_path)
        self.logger.info("Wrote %s job(s) to %s and %s", len(final_jobs), csv_path, html_path)
        return RunResult(
            final_jobs,
            csv_path,
            html_path,
            summary,
            final_stats,
            final_discovery_report,
            raw_debug_path,
            rejected_debug_path,
            run_summary_path,
            bucket_summary_path,
            rejected_title_audit_path,
        )

    def collect(
        self,
        *,
        window: timedelta,
        limit: int,
        output: str,
        sources: Iterable[str] | None = None,
    ) -> list[JobPosting]:
        result = self.run(
            windows=[(f"{int(window.total_seconds() // 3600)} hour(s)", window)],
            limit=limit,
            output=output,
            sources=sources,
        )
        return result.jobs

    def _collect_raw(
        self,
        *,
        since,
        limit: int,
        sources: Iterable[str] | None = None,
    ) -> tuple[list[JobPosting], DiscoveryReport]:
        adapters = build_adapters(self.context, sources, self.settings.source_toggles)
        all_jobs: list[JobPosting] = []
        discovery_report = DiscoveryReport()

        self.logger.info("Searching %s source(s) since %s", len(adapters), since.date().isoformat())
        with ThreadPoolExecutor(max_workers=min(len(adapters), 6) or 1) as executor:
            futures = {executor.submit(adapter.collect, since, limit): adapter.name for adapter in adapters}
            for future in as_completed(futures):
                source_name = futures[future]
                try:
                    source_jobs = future.result()
                    self.logger.info("%s returned %s raw posting(s)", source_name, len(source_jobs))
                    all_jobs.extend(source_jobs)
                except Exception as exc:
                    self.logger.warning("%s failed: %s", source_name, exc)

        try:
            discovered_jobs, discovery_report = self.discovery_engine.collect(since, limit)
            self.logger.info("discovery returned %s raw posting(s)", len(discovered_jobs))
            all_jobs.extend(discovered_jobs)
        except Exception as exc:
            discovery_report.provider_failures["discovery"] = str(exc)
            self.logger.warning("discovery failed: %s", exc)

        return all_jobs, discovery_report

    def _filter_dedupe_sort(
        self,
        jobs: Iterable[JobPosting],
        since,
        limit: int,
        history_keys: set[str],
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
            enriched = enrich_job(job)
            if not self.settings.include_staffing and enriched.employer_category in {"Staffing-W2", "Consulting"}:
                stats.record_rejection("excluded keywords")
                rejected_rows.append(self._rejected_row(enriched, "staffing disabled"))
                continue

            key = dedupe_key(enriched)
            if key in history_keys:
                stats.bucket_summary.rejected[self._bucket_for_debug(enriched)] += 1
                stats.duplicates_removed += 1
                stats.history_duplicates_removed += 1
                stats.removed_by_duplicate_history += 1
                stats.record_drop_reason("duplicate/history")
                rejected_rows.append(self._rejected_row(enriched, "duplicate/history"))
                continue
            if key in deduped:
                stats.bucket_summary.rejected[self._bucket_for_debug(enriched)] += 1
                stats.duplicates_removed += 1
                stats.removed_by_duplicate_history += 1
                stats.record_drop_reason("duplicate")
                rejected_rows.append(self._rejected_row(enriched, "duplicate"))
                continue
            if is_fuzzy_duplicate(enriched, deduped_values):
                stats.bucket_summary.rejected[self._bucket_for_debug(enriched)] += 1
                stats.duplicates_removed += 1
                stats.fuzzy_duplicates_removed += 1
                stats.record_drop_reason("fuzzy duplicate")
                rejected_rows.append(self._rejected_row(enriched, "fuzzy duplicate"))
                continue
            deduped[key] = enriched
            deduped_values.append(enriched)

        for candidate in deduped.values():
            bucket = classify_job_bucket(candidate)
            if bucket in BUCKET_ORDER:
                stats.bucket_summary.total_collected[bucket] += 1

        candidates = sorted(
            deduped.values(),
            key=self._candidate_sort_key,
            reverse=True,
        )
        candidates = self._apply_top_tier_cap(candidates, limit)
        candidates = self._balanced_candidates(candidates, limit, stats.bucket_summary)
        if self.verify_links:
            selected = self._select_reachable(candidates, limit, stats, rejected_rows)
            self._record_exported_buckets(selected, stats.bucket_summary)
            self._record_recovered_jobs(selected, stats)
            return selected, stats, rejected_rows

        selected = candidates[:limit]
        self._record_exported_buckets(selected, stats.bucket_summary)
        self._record_recovered_jobs(selected, stats)
        return selected, stats, rejected_rows

    def _balanced_candidates(
        self,
        candidates: list[JobPosting],
        limit: int,
        bucket_summary: BucketSummary,
    ) -> list[JobPosting]:
        by_bucket: dict[str, list[JobPosting]] = {bucket: [] for bucket in BUCKET_ORDER}
        overflow: list[JobPosting] = []
        selected: list[JobPosting] = []
        selected_keys: set[str] = set()

        for job in candidates:
            bucket = classify_job_bucket(job)
            if bucket in by_bucket:
                by_bucket[bucket].append(job)

        per_bucket_target = min(BUCKET_TARGET, max(limit // len(BUCKET_ORDER), 1))
        for bucket in BUCKET_ORDER:
            bucket_jobs = by_bucket[bucket]
            take = min(per_bucket_target, len(bucket_jobs), limit - len(selected))
            selected.extend(bucket_jobs[:take])
            selected_keys.update(dedupe_key(job) for job in bucket_jobs[:take])
            overflow.extend(bucket_jobs[take:])
            bucket_summary.fill_behavior.append(
                f"{bucket}: selected {take} of target {per_bucket_target}; available {len(bucket_jobs)}"
            )
            if len(selected) >= limit:
                return selected

        for job in overflow:
            if len(selected) >= limit:
                break
            key = dedupe_key(job)
            if key in selected_keys:
                continue
            selected.append(job)
            selected_keys.add(key)
        if overflow and len(selected) > sum(min(per_bucket_target, len(by_bucket[bucket])) for bucket in BUCKET_ORDER):
            bucket_summary.fill_behavior.append("Filled remaining slots from buckets with extra eligible jobs.")
        return selected

    @staticmethod
    def _record_exported_buckets(jobs: list[JobPosting], bucket_summary: BucketSummary) -> None:
        bucket_summary.exported = {bucket: 0 for bucket in BUCKET_ORDER}
        for job in jobs:
            bucket = classify_job_bucket(job)
            if bucket in bucket_summary.exported:
                bucket_summary.exported[bucket] += 1

    @staticmethod
    def _record_recovered_jobs(jobs: list[JobPosting], stats: FilterStats) -> None:
        counter = Counter(title_pattern(job.title) for job in jobs if matches_recoverable_title(job.title))
        stats.recovered_jobs_count = sum(counter.values())
        stats.recovered_title_patterns = dict(counter.most_common(20))

    @staticmethod
    def _bucket_for_debug(job: JobPosting) -> str:
        bucket = classify_job_bucket(job)
        return bucket if bucket in BUCKET_ORDER else UNCLASSIFIED

    def _select_reachable(
        self,
        candidates: list[JobPosting],
        limit: int,
        stats: FilterStats,
        rejected_rows: list[dict[str, str]],
    ) -> list[JobPosting]:
        selected: list[JobPosting] = []
        max_workers = max(4, min(self.context.max_workers * 2, 24))
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            iterator = iter(candidates)
            future_to_job = {}

            def submit_next() -> bool:
                try:
                    job = next(iterator)
                except StopIteration:
                    return False
                future_to_job[executor.submit(self.http.is_reachable, job.apply_link)] = job
                return True

            for _ in range(min(max_workers, len(candidates))):
                submit_next()

            while future_to_job and len(selected) < limit:
                for future in as_completed(list(future_to_job)):
                    job = future_to_job.pop(future)
                    try:
                        reachable = future.result()
                    except Exception:
                        reachable = False

                    if reachable:
                        selected.append(job)
                        if len(selected) >= limit:
                            break
                    else:
                        stats.link_failures_removed += 1
                        stats.record_drop_reason("link verification")
                        rejected_rows.append(self._rejected_row(job, "link verification"))
                        self.logger.debug("Dropping unreachable apply link: %s", job.apply_link)

                    submit_next()
                    break

            for future in future_to_job:
                future.cancel()
        return selected

    def _candidate_sort_key(self, job: JobPosting):
        priority = {
            "Staffing-W2": 9,
            "Consulting": 8,
            "Healthcare": 7,
            "Insurance": 7,
            "Fintech": 7,
            "Education": 7,
            "Enterprise": 6,
            "Mid-size product": 5,
            "Government": 4,
            "Startup": 3,
            "Low": 2,
            "Unknown": 1,
            "Top-tier tech": 0,
        }
        opt_priority = {"High": 3, "Medium": 2, "Unknown": 1, "Low": 0}
        match_priority = {"High": 3, "Medium": 2, "Unknown": 1, "Low": 0}
        category_priority = priority.get(job.employer_category, 1) if self.settings.prefer_opt_practical_companies else 1
        practicality_priority = opt_priority.get(job.opt_practicality, 1) if self.settings.prefer_opt_practical_companies else 1
        return (
            category_priority,
            practicality_priority,
            match_priority.get(job.match_quality, 1),
            job.posted_at is not None,
            job.posted_at.timestamp() if job.posted_at else 0,
            job.company.lower(),
            job.title.lower(),
        )

    def _apply_top_tier_cap(self, candidates: list[JobPosting], limit: int) -> list[JobPosting]:
        cap_percent = max(0, min(self.settings.top_tier_company_cap_percent, 100))
        top_tier = [job for job in candidates if job.employer_category == "Top-tier tech"]
        practical = [job for job in candidates if job.employer_category != "Top-tier tech"]
        if cap_percent == 0:
            max_top_tier = 0
        elif cap_percent >= 100:
            max_top_tier = limit
        else:
            practical_count = min(len(practical), limit)
            ratio_cap = int(practical_count * cap_percent / (100 - cap_percent))
            limit_cap = int(limit * cap_percent / 100)
            max_top_tier = max(1, min(ratio_cap, limit_cap))
        return practical + top_tier[:max_top_tier]

    def _booster_message(self, exported_count: int, limit: int) -> str:
        if exported_count >= limit:
            return ""
        paid_source_enabled = any(
            self.settings.source_toggles.get(name, False)
            for name in ("adzuna", "apify", "rapidapi", "brave_search", "serpapi", "bing_search", "google_cse")
        )
        search_enabled = any(self.settings.discovery.providers.values())
        if paid_source_enabled or search_enabled:
            return ""
        return "Free sources could not reach target volume. Enable Brave/SerpAPI/Apify/RapidAPI booster for more coverage."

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

    @staticmethod
    def _summary(
        jobs: list[JobPosting],
        stats: FilterStats,
        window_label: str,
        discovery_report: DiscoveryReport | None = None,
    ) -> RunSummary:
        return RunSummary(
            total_found=stats.total_found,
            duplicates_removed=stats.duplicates_removed,
            final_jobs_exported=len(jobs),
            remote_count=sum(1 for job in jobs if job.work_mode == "Remote"),
            hybrid_count=sum(1 for job in jobs if job.work_mode == "Hybrid"),
            onsite_count=sum(1 for job in jobs if job.work_mode == "Onsite"),
            full_time_count=sum(1 for job in jobs if job.employment_type == "Full-time"),
            contract_count=sum(1 for job in jobs if job.employment_type.startswith("Contract")),
            window_label=window_label,
            removed_by_freshness=stats.removed_by_freshness,
            removed_by_location=stats.removed_by_location,
            removed_by_title_role=stats.removed_by_title_role,
            removed_by_seniority=stats.removed_by_seniority,
            removed_by_excluded_keywords=stats.removed_by_excluded_keywords,
            removed_by_c2c=stats.removed_by_c2c,
            removed_by_missing_apply_link=stats.removed_by_missing_apply_link,
            link_failures_removed=stats.link_failures_removed,
            removed_by_duplicate_history=stats.removed_by_duplicate_history,
            fuzzy_duplicates_removed=stats.fuzzy_duplicates_removed,
            recovered_jobs_count=stats.recovered_jobs_count,
            recovered_title_patterns=stats.recovered_title_patterns,
            provider_counts=dict(Counter(job.ats_provider for job in jobs)),
            category_counts=dict(Counter(job.employer_category for job in jobs)),
            opt_counts=dict(Counter(job.opt_practicality for job in jobs)),
            match_counts=dict(Counter(job.match_quality for job in jobs)),
            top_rejection_reasons=dict(Counter(stats.rejection_reason_counts).most_common(10)),
            discovery_report=discovery_report,
        )

    @staticmethod
    def _export_run_summary(summary: RunSummary, output_path: Path) -> None:
        payload = {
            "career_pages_indexed": summary.career_pages_indexed,
            "career_pages_crawled": summary.career_pages_crawled,
            "raw_postings_collected": summary.total_found,
            "removed_by_freshness": summary.removed_by_freshness,
            "removed_by_us_location": summary.removed_by_location,
            "removed_by_title_role_mismatch": summary.removed_by_title_role,
            "removed_by_seniority": summary.removed_by_seniority,
            "removed_by_excluded_keywords": summary.removed_by_excluded_keywords,
            "removed_by_c2c_only": summary.removed_by_c2c,
            "removed_by_missing_apply_link": summary.removed_by_missing_apply_link,
            "removed_by_link_verification": summary.link_failures_removed,
            "removed_by_duplicate_history": summary.removed_by_duplicate_history,
            "fuzzy_duplicates_removed": summary.fuzzy_duplicates_removed,
            "recovered_jobs_count": summary.recovered_jobs_count,
            "top_recovered_title_patterns": summary.recovered_title_patterns,
            "final_jobs_exported": summary.final_jobs_exported,
            "jobs_by_provider": summary.provider_counts or {},
            "employer_category_breakdown": summary.category_counts or {},
            "opt_practicality_breakdown": summary.opt_counts or {},
            "match_quality_breakdown": summary.match_counts or {},
            "top_rejection_reasons": summary.top_rejection_reasons or {},
            "message": summary.booster_message,
            "discovery": {
                "urls_discovered": summary.discovery_report.urls_discovered if summary.discovery_report else 0,
                "urls_successfully_parsed": summary.discovery_report.urls_successfully_parsed if summary.discovery_report else 0,
                "urls_rejected": summary.discovery_report.urls_rejected if summary.discovery_report else 0,
                "jobs_extracted": summary.discovery_report.jobs_extracted if summary.discovery_report else 0,
                "provider_failures": summary.discovery_report.provider_failures if summary.discovery_report else {},
            },
        }
        output_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    @staticmethod
    def _export_bucket_summary(bucket_summary: BucketSummary, output_path: Path) -> None:
        output_path.write_text(json.dumps(bucket_summary.as_dict(), indent=2), encoding="utf-8")

    def close(self) -> None:
        self.cache.close()
